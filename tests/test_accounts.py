"""Authentication, class ownership, migration and deployment reset contracts."""
import http.cookiejar
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import platform_server as app
import accounts


class AccountsTest(unittest.TestCase):
    def test_projectless_class_cannot_read_default_class_files(self):
        status, uploaded = self.req(self.admin, '/api/files', {'name': '管理员资料.md', 'content': 'cHJpdmF0ZSBkb2N1bWVudA=='})
        self.assertEqual(status, 200)
        file_id = uploaded['file']['id']
        _, cid, teacher = self.teacher_class()
        student = self.student(cid)
        for client in (teacher, student):
            self.assertEqual(self.req(client, '/api/files')[1]['files'], [])
            with self.assertRaises(urllib.error.HTTPError) as caught:
                client.open(self.base + '/api/files/' + file_id)
            self.assertEqual(caught.exception.code, 404)
        self.assertFalse(any(row['event_type'] == 'file_upload' for row in self.req(teacher, '/api/export?format=json')[1]))
        self.assertEqual(self.req(teacher, '/api/files', {'name': '本班资料.md', 'content': 'b3duIGRvY3VtZW50'})[0], 200)
        self.assertEqual([item['name'] for item in self.req(teacher, '/api/files')[1]['files']], ['本班资料.md'])
        self.assertEqual(self.req(self.admin, '/api/files')[1]['files'][0]['name'], '管理员资料.md')

    def test_invalid_save_group_returns_json_without_modifying_state(self):
        for group in ('invalid', [], {}):
            request = urllib.request.Request(self.base + '/api/state', method='PUT', data=json.dumps({'state': {'groupId': group}}).encode(), headers={'Content-Type': 'application/json'})
            with self.subTest(group=group), self.assertRaises(urllib.error.HTTPError) as caught:
                self.admin.open(request, timeout=5)
            with caught.exception as response:
                self.assertEqual(response.code, 400)
                self.assertIn('小组', json.loads(response.read())['error'])

    def test_hint_receipts_are_isolated_between_projectless_classes(self):
        default_student = self.student()
        _, cid, _ = self.teacher_class()
        other_student = self.student(cid)
        body = {'done': '已圈出数量', 'issue': '单位不清楚', 'requestId': 'same-request-id'}
        with mock.patch.object(app, 'ark_hint', return_value=('请先核对两个数量的单位。', 1, 'ok')) as upstream:
            for client in (default_student, other_student, default_student):
                self.assertEqual(self.req(client, '/api/hints', body)[0], 200)
            self.assertEqual(upstream.call_count, 2)
        with app.database() as db:
            receipts = {row[0] for row in db.execute('SELECT project_id FROM classroom_requests WHERE request_id=?', (body['requestId'],))}
        self.assertEqual(receipts, {'', 'class:' + cid})

    def test_login_limit_cannot_be_bypassed_with_class_or_username_padding(self):
        try:
            for index in range(10):
                status, _ = self.req(self.client(), '/api/login', {'role': 'teacher', 'username': 'admin_teacher' + ' ' * (index % 2), 'password': 'incorrect', 'classId': 'made-up-' + str(index)})
                self.assertEqual(status, 401)
            status, _ = self.req(self.client(), '/api/login', {'role': 'teacher', 'username': 'admin_teacher', 'password': 'AdminPassword#2026', 'classId': 'another-class'})
            self.assertEqual(status, 429)
        finally:
            with app.LOGIN_LOCK:
                for key in list(app.LOGIN_FAILURES):
                    if key[-1] == 'admin_teacher':
                        app.LOGIN_FAILURES.pop(key)

    def test_legacy_class_reset_preserves_other_classes_and_teacher_templates(self):
        app.state_put('group:1', {'workspace': {'problem': '默认班级记录'}})
        _, cid, teacher = self.teacher_class()
        token = accounts.CLASS_CONTEXT.set(cid)
        app.state_put('group:1', {'workspace': {'problem': '另一班记录'}})
        accounts.CLASS_CONTEXT.reset(token)
        with app.database() as db:
            db.execute('INSERT INTO states VALUES(?,?,?)', ('teacher:1:field-templates', '{"items":["私有模板"]}', app.utc_now()))
        self.assertEqual(self.req(teacher, '/api/state/reset', {})[0], 200)
        self.assertEqual(app.state_get('group:1')['workspace']['problem'], '默认班级记录')
        token = accounts.CLASS_CONTEXT.set(cid)
        self.assertEqual(app.state_get('group:1'), {})
        app.state_put('group:1', {'workspace': {'problem': '另一班新记录'}})
        accounts.CLASS_CONTEXT.reset(token)
        self.assertEqual(self.req(self.admin, '/api/state/reset', {})[0], 200)
        token = accounts.CLASS_CONTEXT.set(cid)
        self.assertEqual(app.state_get('group:1')['workspace']['problem'], '另一班新记录')
        accounts.CLASS_CONTEXT.reset(token)
        with app.database() as db:
            self.assertIsNotNone(db.execute("SELECT 1 FROM states WHERE scope='teacher:1:field-templates'").fetchone())

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.patches=[mock.patch.object(app,key,value) for key,value in {
            'DATA_DIR':Path(self.tmp.name),'UPLOAD_DIR':Path(self.tmp.name)/'uploads',
            'DB_PATH':Path(self.tmp.name)/'test.db','SETUP_TOKEN_FILE':Path(self.tmp.name)/'setup-token',
        }.items()]
        self.patches.append(mock.patch.dict(os.environ,{'MPT_ENV':'development','MPT_TEACHER_USERNAME':'','MPT_TEACHER_PASSWORD':'','MPT_RESET_DATA_ONCE':'','MPT_ACCOUNT_ENCRYPTION_KEY':''}))
        for patch in self.patches:patch.start()
        app.PROJECT_CONTEXT.set('');accounts.CLASS_CONTEXT.set('');app.init_database()
        app.initialize_platform('admin_teacher','AdminPassword#2026',count=3)
        self.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
        self.admin=self.client();self.assertEqual(self.req(self.admin,'/api/login',{'role':'teacher','username':'admin_teacher','password':'AdminPassword#2026'})[0],200)

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        for patch in reversed(self.patches):patch.stop()
        app.PROJECT_CONTEXT.set('');accounts.CLASS_CONTEXT.set('');self.tmp.cleanup()

    def client(self):
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def req(self,client,path,body=None):
        request=urllib.request.Request(self.base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with client.open(request,timeout=15) as response:return response.status,json.loads(response.read())
        except urllib.error.HTTPError as error:return error.code,json.loads(error.read())

    def manage(self,body):
        status,data=self.req(self.admin,'/api/admin/access',body);self.assertEqual(status,200,data);return data

    def teacher_class(self,name='二班',count=3):
        tid=self.manage({'action':'teacher_save','username':'second_teacher','password':'SecondPassword#2026'})['teacherId']
        cid=self.manage({'action':'class_save','name':name,'teacherId':tid,'groupCount':count})['classId']
        teacher=self.client();self.assertEqual(self.req(teacher,'/api/login',{'role':'teacher','username':'second_teacher','password':'SecondPassword#2026'})[0],200)
        return tid,cid,teacher

    def student(self,cid='default',group=1,code='01'):
        with app.database() as db:
            row=db.execute('SELECT t.student_login_code FROM teachers t JOIN school_classes c ON c.teacher_id=t.id WHERE c.id=?',(cid,)).fetchone()
        student_code=row[0] if row else ''
        client=self.client();self.assertEqual(self.req(client,'/api/login',{'role':'student','classId':cid,'groupId':group,'studentCode':student_code})[0],200);return client

    def publish(self,pid,text):
        token=app.PROJECT_CONTEXT.set(pid)
        state=app.state_get('class');state.update(published=True,currentStage=5);app.state_put('class',state)
        app.state_put('group:1',{'workspace':{'problem':text}});app.PROJECT_CONTEXT.reset(token)

    def test_class_names_normalize_without_changing_complete_names(self):
        cases = [('4', '4班'), (' ４ ', '4班'), ('4 班', '4班'), ('四', '四班'),
                 ('四班', '四班'), ('初二（4）班', '初二（4）班'), ('实验班', '实验班'), ('  ', '')]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(accounts.normalize_class_name(value), expected)

    def test_classless_accounts_cannot_read_or_reset_another_class_legacy_state(self):
        app.state_put('group:1', {'workspace': {'problem': '管理员班级的记录'}})
        status, registered = self.req(self.client(), '/api/teacher/register', {'username': 'classless_teacher', 'password': 'ClasslessPassword#2026'})
        self.assertEqual(status, 201)
        teacher = self.client()
        self.assertEqual(self.req(teacher, '/api/login', {'role': 'teacher', 'username': 'classless_teacher', 'password': 'ClasslessPassword#2026'})[0], 200)
        student = self.client()
        self.assertEqual(self.req(student, '/api/login', {'role': 'student', 'groupId': 1, 'studentCode': registered['studentLoginCode']})[0], 200)
        for client in (teacher, student):
            self.assertEqual(self.req(client, '/api/state')[0], 409)
            self.assertEqual(self.req(client, '/api/class-board')[0], 409)
            self.assertEqual(self.req(client, '/api/projects')[1]['projects'], [])
        self.assertEqual(self.req(teacher, '/api/state/reset', {})[0], 409)
        self.assertEqual(self.req(teacher, '/api/student-login-code')[0], 200)
        self.assertEqual(app.state_get('group:1')['workspace']['problem'], '管理员班级的记录')

    def test_student_project_access_checks_the_actual_group_count(self):
        self.manage({'action': 'class_save', 'name': '另一个班', 'teacherId': 1, 'groupCount': 5})
        status, created = self.req(self.admin, '/api/projects', {'action': 'create', 'name': '三组课堂'})
        self.assertEqual(status, 201)
        pid = created['projectId']
        self.publish(pid, '本项目记录')
        with app.database() as db:
            code = db.execute('SELECT student_login_code FROM teachers WHERE id=1').fetchone()[0]
        student = self.client()
        self.assertEqual(self.req(student, '/api/login', {'role': 'student', 'groupId': 20, 'studentCode': code})[0], 200)
        self.assertIsNone(self.req(student, '/api/session')[1]['projectId'])
        self.assertEqual(self.req(student, '/api/state')[0], 409)
        self.assertEqual(self.req(student, '/api/projects', {'projectId': pid})[0], 403)
        # Sessions issued by older versions must also fail the access check.
        with app.database() as db:
            db.execute("UPDATE sessions SET project_id=?,class_id=NULL WHERE role='student'", (pid,))
        self.assertEqual(self.req(student, '/api/state')[0], 403)
        valid = self.client()
        self.assertEqual(self.req(valid, '/api/login', {'role': 'student', 'groupId': 3, 'studentCode': code})[0], 200)
        self.assertEqual(self.req(valid, '/api/session')[1]['classId'], 'default')
        self.assertEqual(self.req(valid, '/api/state')[1]['state']['groupId'], 3)

    def test_course_material_download_is_bound_to_the_selected_project(self):
        pid = self.req(self.admin, '/api/projects', {'action': 'create', 'name': '材料所属项目'})[1]['projectId']
        self.publish(pid, '任务')
        token = app.PROJECT_CONTEXT.set(pid)
        app.state_put('project-plan', {'supportMaterial': {'id': 'shared-document', 'name': '教案.txt'}})
        app.PROJECT_CONTEXT.reset(token)
        tid, _, teacher = self.teacher_class()
        self.assertEqual(self.req(teacher, '/api/projects', {'action': 'create', 'name': '其他教师项目'})[0], 201)
        with app.database() as db:
            db.execute('INSERT INTO course_material VALUES(?,?,?)', ('shared-document', '教案.txt', b'private lesson content'))
            db.execute('INSERT INTO course_resources(id,owner,name,mime,source,created_at) VALUES(?,?,?,?,?,?)', ('own-resource', tid, '清单.txt', 'text/plain', b'own resource', app.utc_now()))
        url = self.base + '/api/lesson-plan/material?id=shared-document'
        with self.assertRaises(urllib.error.HTTPError) as caught:
            teacher.open(url)
        self.assertEqual(caught.exception.code, 404)
        with self.admin.open(url) as response:
            self.assertEqual(response.read(), b'private lesson content')
        with teacher.open(self.base + '/api/lesson-plan/material?id=own-resource') as response:
            self.assertEqual(response.read(), b'own resource')

    def test_invalid_query_and_login_role_return_validation_errors(self):
        self.assertEqual(self.req(self.admin, '/api/state?group=invalid')[0], 400)
        self.assertEqual(self.req(self.client(), '/api/login', {'role': [], 'username': 'test', 'password': 'test'})[0], 400)

    def test_lesson_uploads_and_private_jobs_are_project_scoped(self):
        first = self.req(self.admin, '/api/projects', {'action': 'create', 'name': '甲项目'})[1]['projectId']
        with app.database() as db:
            db.execute("INSERT INTO lesson_jobs(id,owner,name,source,status,detail,created_at,project_scope) "
                       "VALUES('job-a',1,'教案.docx',?,'ready','',?,?)",
                       (b'original', app.utc_now(), app.state_scope('project-plan', first)))
            db.execute("INSERT INTO lesson_jobs(id,owner,name,source,status,detail,created_at) "
                       "VALUES('legacy',1,'旧教案.docx',?,'ready','',?)", (b'legacy', app.utc_now()))
        path = '/api/lesson-plan'
        upload = {'name': '清单.txt', 'content': 'QQ=='}
        old = self.req(self.admin, path + '/resources', upload)[1]['id']
        self.assertEqual(self.req(self.admin, '/api/projects', {'action': 'create', 'name': '乙项目'})[0], 201)
        snapshot = self.req(self.admin, path)[1]
        self.assertIsNone(snapshot['job'])
        self.assertEqual(snapshot['resources'], [])
        self.assertEqual([r['id'] for r in snapshot['historyResources']], [old])
        self.assertEqual([r['id'] for r in snapshot['legacySources']], ['legacy'])
        with self.admin.open(self.base + path + '/source?id=legacy&download=1') as response:
            self.assertEqual(response.read(), b'legacy')
        self.assertEqual(self.req(self.admin, path + '/source?id=job-a')[0], 404)
        with mock.patch.dict(os.environ, {'ARK_API_KEY': 'mocked'}):
            self.assertEqual(self.req(self.admin, path + '/analyze', {'retryId': 'job-a', 'lessonCount': 1})[0], 400)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.admin.open(urllib.request.Request(self.base + path + '/source/job-a', method='DELETE'))
        self.assertEqual(caught.exception.code, 404)
        new = self.req(self.admin, path + '/resources', dict(upload, content='Qg=='))[1]['id']
        body = {'plan': {'title': '乙项目', 'lessons': [{'title': '乙项目'}]}, 'selectedLesson': 1,
                'revision': 0, 'reviewed': True, 'resourceIds': [new, old]}
        self.assertEqual(self.req(self.admin, path + '/publish', dict(body, sourceJobId='job-a', shareSource=True))[0], 400)
        self.assertEqual(self.req(self.admin, path + '/publish', body)[0], 200)
        self.assertEqual([r['id'] for r in self.req(self.admin, path)[1]['resources']], [new, old])
        self.assertEqual(self.req(self.admin, '/api/projects', {'projectId': first})[0], 200)
        snapshot = self.req(self.admin, path)[1]
        self.assertEqual(snapshot['job']['id'], 'job-a')
        self.assertEqual([r['id'] for r in snapshot['resources']], [old])
        with self.admin.open(self.base + path + '/material?id=' + old) as response:
            self.assertEqual(response.read(), b'A')

    def test_resource_used_by_another_project_cannot_be_deleted(self):
        from test_lesson_plans import modern_plan
        first = self.req(self.admin, '/api/projects', {'action': 'create', 'name': '第一个材料项目'})[1]['projectId']
        with app.database() as db:
            db.execute('INSERT INTO course_resources(id,owner,name,mime,source,created_at) VALUES(?,?,?,?,?,?)', ('shared-resource', 1, '清单.txt', 'text/plain', b'shared resource', app.utc_now()))
        body = {'plan': modern_plan(), 'selectedLesson': 1, 'revision': 0, 'reviewed': True, 'resourceIds': ['shared-resource']}
        self.assertEqual(self.req(self.admin, '/api/lesson-plan/publish', body)[0], 200)
        second = self.req(self.admin, '/api/projects', {'action': 'create', 'name': '第二个材料项目'})[1]['projectId']
        self.assertEqual(self.req(self.admin, '/api/lesson-plan/publish', body)[0], 200)
        request = urllib.request.Request(self.base + '/api/lesson-plan/resources/shared-resource', method='DELETE')
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.admin.open(request)
        self.assertEqual(caught.exception.code, 409)
        with self.admin.open(self.base + '/api/lesson-plan/material?id=shared-resource') as response:
            self.assertEqual(response.read(), b'shared resource')
        self.assertEqual(self.req(self.admin, '/api/projects', {'projectId': first})[0], 200)
        self.assertEqual(self.req(self.admin, '/api/lesson-plan/publish', dict(body, revision=1, resourceIds=[]))[0], 200)
        self.assertEqual(self.req(self.admin, '/api/projects', {'projectId': second})[0], 200)
        with self.admin.open(request) as response:
            self.assertEqual(json.loads(response.read()), {'ok': True})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.admin.open(self.base + '/api/lesson-plan/material?id=shared-resource')
        self.assertEqual(caught.exception.code, 404)

    def test_registration_recovers_from_invalid_or_changed_environment_key(self):
        from cryptography.fernet import Fernet
        original = (app.DATA_DIR / 'account-encryption.key').read_bytes()
        for index, configured in enumerate(('not-a-fernet-key', Fernet.generate_key().decode())):
            with self.subTest(configured=index), mock.patch.dict(os.environ, {'MPT_ACCOUNT_ENCRYPTION_KEY': configured}):
                username = f'recovered_teacher{index}'
                code, data = self.req(self.client(), '/api/teacher/register', {'username': username, 'password': 'TeacherPassword#2026'})
                self.assertEqual(code, 201, data)
                self.assertEqual(self.manage({'action': 'teacher_password', 'teacherId': data['teacherId']})['password'], 'TeacherPassword#2026')
                self.assertEqual(self.manage({'action': 'teacher_password', 'teacherId': 1})['password'], 'AdminPassword#2026')
                self.assertEqual(self.req(self.client(), '/api/login', {'role': 'teacher', 'username': username, 'password': 'TeacherPassword#2026'})[0], 200)
        self.assertEqual((app.DATA_DIR / 'account-encryption.key').read_bytes(), original)

    def test_valid_environment_key_restores_missing_or_damaged_key_file(self):
        path = app.DATA_DIR / 'account-encryption.key'
        original = path.read_bytes()
        for contents in (None, b'damaged-key'):
            if contents is None:
                path.unlink()
            else:
                path.write_bytes(contents)
            with mock.patch.dict(os.environ, {'MPT_ACCOUNT_ENCRYPTION_KEY': original.decode()}):
                self.assertEqual(self.manage({'action': 'teacher_password', 'teacherId': 1})['password'], 'AdminPassword#2026')
            self.assertEqual(path.read_bytes(), original)

    def test_lost_key_does_not_replace_existing_encrypted_passwords(self):
        path = app.DATA_DIR / 'account-encryption.key'
        path.unlink()
        with app.database() as db:
            before = list(db.execute('SELECT * FROM teacher_passwords'))
        with mock.patch.dict(os.environ, {'MPT_ACCOUNT_ENCRYPTION_KEY': 'invalid'}):
            status, data = self.req(self.client(), '/api/teacher/register', {'username': 'new_teacher', 'password': 'TeacherPassword#2026'})
            self.assertEqual(status, 400)
            self.assertIn('恢复原', data['error'])
            self.assertEqual(self.req(self.client(), '/api/login', {'role': 'teacher', 'username': 'admin_teacher', 'password': 'AdminPassword#2026'})[0], 200)
        with app.database() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM teacher_passwords')], [tuple(row) for row in before])
            self.assertIsNone(db.execute("SELECT 1 FROM teachers WHERE username='new_teacher'").fetchone())
        self.assertFalse(path.exists())

    def test_first_key_creation_is_shared_by_concurrent_registrations(self):
        with app.database() as db:
            db.execute('DELETE FROM teacher_passwords')
        (app.DATA_DIR / 'account-encryption.key').unlink()
        with mock.patch.dict(os.environ, {'MPT_ACCOUNT_ENCRYPTION_KEY': 'invalid'}), ThreadPoolExecutor(max_workers=8) as pool:
            ciphers = list(pool.map(lambda _: accounts.cipher(app), range(8)))
        token = ciphers[0].encrypt(b'password')
        for selected in ciphers:
            self.assertEqual(selected.decrypt(token), b'password')

    def test_database_errors_return_json_across_api_modules_and_methods(self):
        for method, path in (('GET', '/api/state'), ('GET', '/api/admin/access'),
                             ('GET', '/api/classroom/config'), ('GET', '/api/lesson-plan/current'),
                             ('POST', '/api/teacher/register'), ('POST', '/api/login'),
                             ('PUT', '/api/state'), ('DELETE', '/api/files/abcdef')):
            with self.subTest(method=method, path=path), mock.patch.object(app, 'database', side_effect=sqlite3.OperationalError('database is locked')):
                body = json.dumps({'username': 'new_teacher', 'password': 'TeacherPassword#2026'}).encode() if path == '/api/teacher/register' else b'{}'
                request = urllib.request.Request(self.base + path, method=method, data=body if method in ('POST', 'PUT') else None, headers={'Content-Type': 'application/json'})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.admin.open(request, timeout=5)
                with caught.exception as response:
                    self.assertEqual(response.code, 503)
                    self.assertIn('application/json', response.headers['Content-Type'])
                    self.assertIn('error', json.loads(response.read()))

    def test_project_class_name_is_stored_canonically_and_legacy_class_is_reused(self):
        body = {'action': 'create', 'name': '班级输入测试', 'school': '测试学校',
                'grade': '八年级', 'className': ' ４ ', 'groupCount': 3}
        status, created = self.req(self.admin, '/api/projects', body)
        self.assertEqual(status, 201, created)
        with app.database() as db:
            cid = db.execute('SELECT class_id FROM project_classes WHERE project_id=?', (created['projectId'],)).fetchone()[0]
            self.assertEqual(db.execute('SELECT name FROM school_classes WHERE id=?', (cid,)).fetchone()[0], '4班')
            # Existing installations may still contain the old numeric class name.
            db.execute("UPDATE school_classes SET name='4' WHERE id=?", (cid,))
        self.assertEqual(self.req(self.admin, '/api/session')[1]['className'], '4班')
        self.assertEqual(self.req(self.admin, '/api/state')[1]['state']['className'], '4班')
        self.assertEqual(self.req(self.admin, '/api/projects')[1]['projects'][0]['className'], '4班')
        status, second = self.req(self.admin, '/api/projects', dict(body, name='同班第二个项目', className='4班'))
        self.assertEqual(status, 201, second)
        with app.database() as db:
            reused = db.execute('SELECT class_id FROM project_classes WHERE project_id=?', (second['projectId'],)).fetchone()[0]
        self.assertEqual(reused, cid)
        status, data = self.req(self.admin, '/api/projects', dict(body, name='人数填错的项目', groupCount=12))
        self.assertEqual(status, 409, data)
        self.assertEqual(data['state']['groupCount'], 3)
        self.assertEqual(len(self.req(self.admin, '/api/projects')[1]['projects']), 2)
        self.assertEqual(self.req(self.admin, '/api/projects', dict(body, className='   '))[0], 400)

    def test_student_code_login_does_not_require_class_context(self):
        first=self.student();self.assertEqual(self.req(first,'/api/session')[1]['classId'],'default')
        _,cid,_=self.teacher_class()
        with app.database() as db:
            teacher_code=db.execute('SELECT student_login_code FROM teachers WHERE username=?',('second_teacher',)).fetchone()[0]
            db.execute('DELETE FROM class_groups WHERE class_id=?',(cid,))
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','groupId':1,'studentCode':teacher_code})[0],200)
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','groupId':1,'studentCode':'0000'})[0],401)
        second=self.student(cid);self.assertEqual(self.req(second,'/api/session')[1]['classId'],cid)
        with app.database() as db: code=db.execute('SELECT student_login_code FROM teachers WHERE id=(SELECT teacher_id FROM school_classes WHERE id=?)',(cid,)).fetchone()[0]
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','classId':cid,'groupId':99,'studentCode':code})[0],401)
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','classId':'missing','groupId':1,'studentCode':code})[0],200)

    def test_teacher_and_student_project_and_group_data_are_bound_to_class(self):
        _,cid,teacher=self.teacher_class()
        pid1=self.req(self.admin,'/api/projects',{'action':'create','name':'一班采购'})[1]['projectId']
        pid2=self.req(teacher,'/api/projects',{'action':'create','name':'二班采购'})[1]['projectId']
        self.publish(pid1,'一班自己的记录');self.publish(pid2,'二班自己的记录')
        first=self.student();second=self.student(cid)
        self.assertEqual([p['id'] for p in self.req(first,'/api/projects')[1]['projects']],[pid1])
        self.assertEqual([p['id'] for p in self.req(second,'/api/projects')[1]['projects']],[pid2])
        self.assertEqual(self.req(first,'/api/projects',{'action':'select','projectId':pid2})[0],403)
        self.assertEqual(self.req(teacher,'/api/projects',{'action':'select','projectId':pid1})[0],403)
        self.assertEqual(self.req(first,'/api/state')[1]['state']['workspace']['problem'],'一班自己的记录')
        self.assertEqual(self.req(second,'/api/state')[1]['state']['workspace']['problem'],'二班自己的记录')
        self.assertEqual(self.req(second,'/api/state')[1]['state']['className'],'二班')
        self.assertEqual(self.req(teacher,'/api/admin/access')[0],403)
        self.assertEqual(self.req(second,'/api/admin/access')[0],403)

    def test_password_view_is_admin_only_encrypted_and_never_in_overview(self):
        tid,_,teacher=self.teacher_class()
        overview=self.req(self.admin,'/api/admin/access')[1]
        self.assertNotIn('SecondPassword#2026',json.dumps(overview))
        self.assertEqual(self.manage({'action':'teacher_password','teacherId':tid})['password'],'SecondPassword#2026')
        self.assertEqual(self.req(teacher,'/api/admin/access',{'action':'teacher_password','teacherId':tid})[0],403)
        with app.database() as db:
            encrypted=db.execute('SELECT encrypted FROM teacher_passwords WHERE teacher_id=?',(tid,)).fetchone()[0]
        self.assertNotIn('SecondPassword',encrypted)
        self.manage({'action':'teacher_save','teacherId':tid,'username':'second_teacher','password':'NewPassword#2026'})
        self.assertFalse(self.req(teacher,'/api/session')[1]['authenticated'])
        self.assertEqual(self.manage({'action':'teacher_password','teacherId':tid})['password'],'NewPassword#2026')

    def test_group_changes_are_class_local_and_shrink_preserves_original_work(self):
        tid,cid,teacher=self.teacher_class(count=4)
        other=self.student('default');student=self.student(cid,4,'04')
        pid=self.req(teacher,'/api/projects',{'action':'create','name':'班级项目'})[1]['projectId']
        token=app.PROJECT_CONTEXT.set(pid);app.state_put('group:4',{'workspace':{'problem':'第4组原始记录'}});app.PROJECT_CONTEXT.reset(token)
        self.manage({'action':'class_save','classId':cid,'name':'二班','teacherId':tid,'groupCount':2,'codes':['11','22']})
        self.assertFalse(self.req(student,'/api/session')[1]['authenticated'])
        self.assertTrue(self.req(other,'/api/session')[1]['authenticated'])
        with app.database() as db: code=db.execute('SELECT student_login_code FROM teachers WHERE id=?',(tid,)).fetchone()[0]
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','classId':cid,'groupId':3,'studentCode':code})[0],200)
        self.student(cid,1,'11')
        self.manage({'action':'class_save','classId':cid,'name':'二班','teacherId':tid,'groupCount':4,'codes':['11','22','03','04']})
        token=app.PROJECT_CONTEXT.set(pid);self.assertEqual(app.state_get('group:4')['workspace']['problem'],'第4组原始记录');app.PROJECT_CONTEXT.reset(token)

    def test_railway_reset_is_once_backed_up_and_keeps_only_admin_identity(self):
        self.teacher_class();self.req(self.admin,'/api/projects',{'action':'create','name':'即将清空'})
        with mock.patch.dict(os.environ,{'MPT_RESET_DATA_ONCE':'acceptance-1'}):
            accounts.reset_on_startup(app)
            with app.database() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM projects').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM teachers').fetchone()[0],1)
                db.execute('INSERT INTO projects VALUES(?,?,?,?)',('retained','清空后新项目',app.utc_now(),1))
            accounts.reset_on_startup(app)
            with app.database() as db:self.assertEqual(db.execute('SELECT count(*) FROM projects').fetchone()[0],1)
        self.assertEqual(len(list((app.DATA_DIR/'backups').glob('*.db'))),1)
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'teacher','username':'admin_teacher','password':'AdminPassword#2026'})[0],200)

    def test_old_codes_and_join_tokens_are_not_authentication_paths(self):
        for path in ('/api/admin/recover','/api/classroom/join','/api/classroom/join-token','/api/admin/factory-reset'):
            self.assertEqual(self.req(self.client(),path,{})[0],410)
        status, registered=self.req(self.client(),'/api/teacher/register',{'username':'registered_teacher','password':'RegisteredPassword#2026'})
        self.assertEqual(status,201);self.assertRegex(registered['studentLoginCode'],r'^\d{4}$')
        self.assertEqual(self.req(self.admin,'/api/admin/access',{'action':'teacher_invite'})[0],400)
        self.assertEqual(self.req(self.client(),'/api/login',{'role':'student','groupId':1,'classCode':'OLD','groupCode':'TEAM01'})[0],401)

    def test_registered_teacher_code_keeps_classless_student_session(self):
        status, registered = self.req(self.client(), '/api/teacher/register', {
            'username': 'self_registered_teacher',
            'password': 'RegisteredPassword#2026',
        })
        self.assertEqual(status, 201)
        teacher = self.client()
        self.assertEqual(self.req(teacher, '/api/login', {
            'role': 'teacher',
            'username': 'self_registered_teacher',
            'password': 'RegisteredPassword#2026',
        })[0], 200)
        self.assertEqual(self.req(teacher, '/api/projects', {
            'action': 'create', 'name': '注册教师项目', 'school': '测试学校',
            'grade': '七年级', 'className': '2班', 'groupCount': 3,
        })[0], 201)
        student = self.client()
        self.assertEqual(self.req(student, '/api/login', {
            'role': 'student', 'groupId': 1,
            'studentCode': registered['studentLoginCode'],
        })[0], 200)
        session_status, session = self.req(student, '/api/session')
        self.assertEqual(session_status, 200)
        self.assertTrue(session['authenticated'])
        projects_status, projects = self.req(student, '/api/projects')
        self.assertEqual(projects_status, 200)
        self.assertEqual([item['name'] for item in projects['projects']], ['注册教师项目'])


if __name__=='__main__':unittest.main()
