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
