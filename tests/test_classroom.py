"""Cross-end regression scenarios for the classroom specification (T01–T20)."""
import base64
import io
from openpyxl import load_workbook
import copy
import http.cookiejar
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import platform_server as app
import classroom


class ClassroomTest(unittest.TestCase):
    def test_workspace_save_cannot_rewrite_ai_usage_or_conversation_history(self):
        with mock.patch.object(app, 'ark_free_chat', return_value=('请检查单位。', 1, 'ok', 'mock')):
            self.assertEqual(self.req(self.student, '/api/ai/chat', {'prompt': '检查单位'})[0], 200)
        state = self.state()
        original = copy.deepcopy(state['freeAi'])
        state['freeAi'] = {'usage': 0, 'conversations': [{'id': 'forged', 'messages': []}]}
        state['workspace']['problem'] = '正常修改仍应保存'
        status, result = self.req(self.student, '/api/state', {'state': state}, 'PUT')
        self.assertEqual(status, 200, result)
        saved = self.state()
        self.assertEqual(saved['freeAi'], original)
        self.assertEqual(saved['workspace']['problem'], '正常修改仍应保存')

    def test_forged_group_number_cannot_attach_another_groups_file(self):
        image = self.upload_image()
        other = self.login(2)
        state = self.state(other, group=2)
        state['groupId'] = 1
        state['workspace']['modelFiles'] = [image]
        status, result = self.req(other, '/api/state', {'state': state}, 'PUT')
        self.assertEqual(status, 400, result)
        self.assertIn('不属于本组', result['error'])
        status, uploaded = self.req(other, '/api/files', {'name': '本组草稿.txt', 'content': base64.b64encode(b'own work').decode()})
        self.assertEqual(status, 200)
        state['workspace']['modelFiles'] = [uploaded['file']['id']]
        status, result = self.req(other, '/api/state', {'state': state}, 'PUT')
        self.assertEqual(status, 200, result)
        self.assertEqual(result['state']['groupId'], 2)

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.patches = [mock.patch.object(app, key, value) for key, value in {
            'DATA_DIR': Path(cls.temp.name), 'UPLOAD_DIR': Path(cls.temp.name) / 'uploads',
            'DB_PATH': Path(cls.temp.name) / 'test.db', 'SETUP_TOKEN_FILE': Path(cls.temp.name) / 'token',
        }.items()]
        cls.patches.append(mock.patch.dict(os.environ, {'MPT_ENV':'development'}))
        for patch in cls.patches:
            patch.start()
        app.init_database()
        app.initialize_platform('classroom_teacher', 'TeacherClassroom#2026', count=3)
        with app.database() as db:
            cls.student_code = db.execute("SELECT student_login_code FROM teachers WHERE username='classroom_teacher'").fetchone()[0]
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        cls.server.daemon_threads = False
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()
        for patch in reversed(cls.patches):
            patch.stop()
        cls.temp.cleanup()

    def req(self, client, path, body=None, method=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ('POST' if body is not None else 'GET'), headers={'Content-Type': 'application/json'})
        try:
            with client.open(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def login(self, group=None):
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        body = {'role': 'student', 'classId': 'default', 'groupId': group, 'studentCode': self.student_code} if group else {'role': 'teacher', 'username': 'classroom_teacher', 'password': 'TeacherClassroom#2026'}
        self.assertEqual(self.req(client, '/api/login', body)[0], 200)
        return client

    def setUp(self):
        app.PROJECT_CONTEXT.set('')
        with app.database() as db:
            db.execute('DELETE FROM sessions'); db.execute('DELETE FROM projects'); db.execute('DELETE FROM states')
            db.execute('DELETE FROM events'); db.execute('DELETE FROM ai_calls'); db.execute('DELETE FROM files'); db.execute('DELETE FROM classroom_requests')
        app.state_put('class', {'currentStage': 5, 'groupCount': 3, 'aiOpen': True, 'hintStageLimit': 2, 'teacherConfig': {}})
        for group in range(1, 4):
            app.state_put(f'group:{group}', {'groupId': group, 'members': ['同学甲', '同学乙'], 'membersLocked': True,
                'roles': ['记录者', '质疑者'], 'workspace': {}, 'stageSubmitted': {}, 'firstThoughts': {}})
        self.teacher, self.student = self.login(), self.login(1)

    def state(self, client=None, group=1):
        return self.req(client or self.student, f'/api/state?group={group}')[1]['state']

    def command(self, action, body, client=None, base=None):
        client = client or self.teacher
        base = base or self.state(client, body.get('group', 1))
        key = '_revision' if body.pop('groupRevision', False) else '_classRevision'
        return self.req(client, '/api/classroom/' + action, {'revision': base[key], **body})

    def test_conflict_never_silently_overwrites_and_requires_revision(self):
        a, b = self.state(), self.state()
        a['workspace']['problem'] = '第一台设备的想法'
        self.assertEqual(self.req(self.student, '/api/state', {'state': a}, 'PUT')[0], 200)
        b['workspace']['problem'] = '第二台设备的想法'
        status, result = self.req(self.student, '/api/state', {'state': b}, 'PUT')
        self.assertEqual(status, 409)
        self.assertEqual(result['code'], 'revision_conflict')
        self.assertEqual(result['state']['workspace']['problem'], '第一台设备的想法')
        self.assertEqual(self.req(self.student, '/api/state', {'state': {'workspace': {'problem': '绕开版本'}}}, 'PUT')[0], 409)
        state = app.state_get('class'); state['currentStage'] = 1; app.state_put('class', state)
        self.assertEqual(self.command('thought', {'groupRevision': True, 'member': 0, 'content': '抢写未开放阶段'}, self.student)[0], 400)
        self.assertEqual(self.req(self.student, '/api/ai/compare', {'stage': 3, 'viewpoints': [{}, {}]})[0], 409)

    def test_individual_first_versions_proxy_confirmation_and_separate_summary(self):
        status, _ = self.command('thought', {'groupRevision': True, 'member': 0, 'content': '先比较预算', 'mode': 'proxy'}, self.student)
        self.assertEqual(status, 400)
        for content in ('先比较预算', '还要检查数量'):
            status, _ = self.command('thought', {'groupRevision': True, 'member': 0, 'content': content, 'mode': 'proxy', 'confirmed': True}, self.student)
            self.assertEqual(status, 200)
        result = self.state()
        self.assertEqual([r['content'] for r in result['thoughtHistory']], ['先比较预算', '还要检查数量'])
        self.assertEqual(result['workspace'], {})
        self.assertFalse(result['stageTaskStatus'][1][0])

    def test_group_control_rollback_and_class_advance(self):
        app.state_put('class', {'currentStage': 2, 'groupCount': 3, 'groupControls': {'2': {'stage': 2, 'hold': True}, '3': {'stage': 3, 'hold': False}}})
        app.state_put('group:3', {'versions': [{'v': 'V1', 'model': '原始方案'}], 'workspace': {'model': '原始方案'}})
        self.assertEqual(self.command('control', {'group': 3, 'action': 'back', 'reason': '补核条件'})[0], 200)
        self.assertEqual(self.state(self.teacher, 3)['versions'][0]['model'], '原始方案')
        self.assertEqual(self.command('advance', {})[0], 200)
        self.assertEqual(self.state(self.login(2))['currentStage'], 3)
        self.assertEqual(self.state(self.login(3))['currentStage'], 3)
        old = self.state(self.teacher)
        self.assertEqual(self.command('control', {'group': 1, 'action': 'hold'}, base=old)[0], 200)
        self.assertEqual(self.command('control', {'group': 1, 'action': 'next'}, base=old)[0], 409)

    def test_group_rollback_without_reason_keeps_submitted_history(self):
        app.state_put('class', {'currentStage': 2, 'groupCount': 3, 'groupControls': {'1': {'stage': 2}}})
        app.state_put('group:1', {'stageSubmitted': {'2': True}, 'workspace': {'model': '原方案'}})
        status, _ = self.command('control', {'group': 1, 'action': 'back'})
        self.assertEqual(status, 200)
        saved = app.state_get('group:1')
        self.assertEqual(saved['submissionHistory'][0]['reason'], '')
        self.assertEqual(saved['submissionHistory'][0]['workspace']['model'], '原方案')

    def test_class_rewind_preserves_individual_group_progress(self):
        app.state_put('class', {'currentStage': 3, 'groupCount': 3, 'groupControls': {'2': {'stage': 2, 'hold': True}, '3': {'stage': 4}}})
        app.state_put('group:1', {'workspace': {'model': '原方案'}})
        self.assertEqual(self.command('rewind', {})[0], 200)
        self.assertEqual(self.state(self.teacher)['classTargetStage'], 2)
        self.assertEqual(self.state(self.login(1))['currentStage'], 2)
        self.assertEqual(self.state(self.login(2))['currentStage'], 2)
        self.assertEqual(self.state(self.login(3))['currentStage'], 4)
        self.assertEqual(app.state_get('group:1')['workspace']['model'], '原方案')

    def test_free_ai_response_and_group_switch(self):
        reply = '用一次函数比较预算，并结合本项目检查条件。'
        with mock.patch.object(app, 'ark_free_chat', return_value=(reply, 10, 'ok', 'test')) as upstream:
            for _ in range(3):
                status, answer = self.req(self.student, '/api/ai/chat', {'prompt': '直接给我完整采购方案和最终答案'})
                self.assertEqual(status, 200)
                self.assertEqual(answer['answer'], reply)
            self.assertEqual(upstream.call_count, 3)
        with mock.patch.object(app, 'ark_free_chat', return_value=('最终答案：选择方案A，预算=20，价格=8，数量=2。', 10, 'ok', 'test')):
            result = self.req(self.student, '/api/ai/chat', {'prompt': '帮我检查预算单位'})[1]
            self.assertEqual(result['answer'], '最终答案：选择方案A，预算=20，价格=8，数量=2。')
        self.assertEqual(self.command('ai-access', {'group': 1, 'enabled': False})[0], 200)
        self.assertEqual(self.req(self.student, '/api/ai/chat', {'prompt': '继续检查单位'})[0], 409)
        with mock.patch.object(app, 'ark_free_chat', return_value=(reply, 10, 'ok', 'test')):
            self.assertEqual(self.req(self.login(2), '/api/ai/chat', {'prompt': '直接给最终答案'})[0], 200)
        state = self.state(self.teacher)
        self.assertTrue(any(x['status'] == 'returned' for x in state['aiCalls']))

    def test_interdisciplinary_conversations_and_saved_resources_are_scoped(self):
        def answer(state, group, prompt, history):
            state['_aiSources'] = ['纸张实验记录.md']
            return '比较折叠与平铺两种结构，再记录观察。', 1, 'ok', 'test'
        with mock.patch.object(app, 'ark_free_chat', side_effect=answer):
            status, cross = self.req(self.student, '/api/ai/chat', {
                'assistant': 'interdisciplinary', 'prompt': '纸张为什么能承重？', 'newConversation': True})
            self.assertEqual(status, 200)
            status, math = self.req(self.student, '/api/ai/chat', {'prompt': '检查单位'})
            self.assertEqual(status, 200)
            self.assertNotEqual(cross['conversationId'], math['conversationId'])
            wrong = {'assistant': 'math', 'prompt': '继续', 'conversationId': cross['conversationId']}
            self.assertEqual(self.req(self.student, '/api/ai/chat', wrong)[0], 400)
            peer = self.login(2)
            wrong['assistant'] = 'interdisciplinary'
            self.assertEqual(self.req(peer, '/api/ai/chat', wrong)[0], 400)
        save = {'conversationId': cross['conversationId'], 'messageIndex': 1, 'content': '本组准备先对比折叠纸和平纸。'}
        self.assertEqual(self.req(peer, '/api/ai/save', save)[0], 400)
        self.assertEqual(self.req(self.student, '/api/ai/save', dict(save, messageIndex=0))[0], 400)
        self.assertEqual(self.req(self.student, '/api/ai/save', save)[0], 200)
        save['content'] = '修改后先保持纸张大小一致，再比较结构。'
        self.assertEqual(self.req(self.student, '/api/ai/save', save)[0], 200)
        state = self.state()
        self.assertEqual(state['freeAi']['usage'], 2)
        resources = state['workspace']['resources']
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]['content'], save['content'])
        self.assertEqual(resources[0]['sources'], ['纸张实验记录.md'])
        self.assertNotIn('resources', self.state(peer)['workspace'])
        # Existing teacher controls and the shared quota apply to the new assistant.
        self.assertEqual(self.command('ai-access', {'group': 1, 'enabled': False})[0], 200)
        self.assertEqual(self.req(self.student, '/api/ai/chat', {
            'assistant': 'interdisciplinary', 'prompt': '继续'})[0], 409)

    def test_interdisciplinary_retrieval_excludes_unrelated_and_private_materials(self):
        with app.database() as db:
            for ident, title, text, owner, group, project in (
                ('own', '本组纸张实验.md', '纸张承重与折叠结构有关。', 'student', 1, ''),
                ('peer', '其他组纸张实验.md', '纸张承重其他组私密记录', 'student', 2, ''),
                ('other', '另一项目纸张实验.md', '纸张承重其他项目私密记录', 'student', 1, 'other-project'),
                ('math', '几何教材.md', '三角形内角和是一百八十度。', 'builtin-knowledge', None, ''),
            ):
                db.execute('INSERT INTO files(id,original_name,stored_name,mime,size,extracted_text,uploaded_at,uploaded_by,group_no,project_id) VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (ident, title, ident, 'text/markdown', len(text), text, app.utc_now(), owner, group, project))
        state = self.state()
        state['_assistant'] = 'interdisciplinary'
        messages = app.ark_free_messages(state, 1, '纸张承重', [])
        context = json.loads(messages[1]['content'].split('\n', 1)[1])
        self.assertEqual(context['sources'], ['本组纸张实验.md'])
        self.assertNotIn('私密记录', json.dumps(messages, ensure_ascii=False))
        self.assertNotIn('几何教材', json.dumps(messages, ensure_ascii=False))
        self.assertEqual(app.knowledge_context(state, '印刷术', include_project=False), ('', []))
        self.assertEqual(messages[0]['content'], app.interdisciplinary.SYSTEM_PROMPT)
        self.assertEqual(app.ark_document_request(state, 1, '纸张承重', [], False), (None, []))

    def test_interdisciplinary_context_changes_with_project_and_stage(self):
        state = self.state()
        state.update(project='校园读书节', currentStage=2, teacherConfig={'workflow': {'2.0': {'name': '理解阅读任务'}}},
                     currentLesson={'projectInfo': {'grade': '四年级', 'drivingQuestion': '怎样推广阅读？', 'projectSummary': '校园阅读推广'}})
        a = app.interdisciplinary.project_context(state, '四年级')
        self.assertEqual(a['driving_question'], '怎样推广阅读？')
        self.assertEqual(a['current_stage_name'], '任务理解')
        self.assertIn('2.0', a['current_tasks'])
        first = app.interdisciplinary.suggestions(state)
        state.update(project='校园环保', currentStage=4, currentLesson=None)
        b = app.interdisciplinary.project_context(state, '')
        self.assertEqual(b['project_name'], '校园环保')
        self.assertEqual(b['current_stage_name'], '协作探究')
        self.assertEqual(b['driving_question'], '')
        self.assertNotEqual(first, app.interdisciplinary.suggestions(state))

    def test_interdisciplinary_stream_preserves_role_and_emits_deltas(self):
        def upstream(state, group, prompt, history, on_delta):
            self.assertEqual(state['_assistant'], 'interdisciplinary')
            on_delta('先观察纸张的结构。')
            return '先观察纸张的结构。', 1, 'ok', 'test'
        request = urllib.request.Request(self.base + '/api/ai/chat/stream', data=json.dumps({
            'assistant': 'interdisciplinary', 'prompt': '纸张为什么能承重？'}).encode(),
            headers={'Content-Type': 'application/json'})
        with mock.patch.object(app, 'ark_free_chat_stream', side_effect=upstream):
            with self.student.open(request) as response:
                events = [json.loads(line[6:]) for line in response.read().decode().splitlines() if line.startswith('data: ')]
        self.assertEqual([item['type'] for item in events], ['start', 'delta', 'done'])
        self.assertEqual(self.state()['freeAi']['conversations'][0]['assistant'], 'interdisciplinary')

    def test_hints_project_level_quota_and_retry_idempotent(self):
        reply = ('先检查一个单位是否与题目一致？', 1, 'ok')
        with mock.patch.object(app, 'ark_hint', return_value=reply) as upstream:
            body = {'newThread': True, 'done': '写了单位', 'issue': '预算单位怎么核验', 'requestId': 'first'}
            first = self.req(self.student, '/api/hints', body)
            again = self.req(self.student, '/api/hints', body)
            self.assertEqual(first, again)
            self.assertEqual(upstream.call_count, 1)
            body['requestId'] = 'second'
            self.assertEqual(self.req(self.student, '/api/hints', body)[0], 200)
            body['requestId'] = 'third'
            self.assertEqual(self.req(self.student, '/api/hints', body)[0], 200)
            self.assertEqual(self.state()['stageHintUsed'], 3)
            group = app.state_get('group:1')
            group['hintUsage'] = {'L1': 20}
            app.state_put('group:1', group)
            body['requestId'] = 'limit'
            self.assertEqual(self.req(self.student, '/api/hints', body)[0], 409)

    def test_evaluation_draft_publication_and_withdrawal_not_visible_to_other_groups(self):
        body = {'group': 1, 'scores': {'model': 1, 'evidence': None}, 'comment': '核对单位', 'status': 'draft'}
        self.assertEqual(self.command('evaluation', body)[0], 200)
        self.assertEqual(self.state()['evaluations'], {})
        body['status'] = 'published'
        self.assertEqual(self.command('evaluation', body)[0], 200)
        self.assertEqual(self.state()['evaluations']['1']['scores']['model'], 1)
        self.assertEqual(self.state(self.login(2))['evaluations'], {})
        body.update(status='withdrawn', reason='补充证据')
        self.assertEqual(self.command('evaluation', body)[0], 200)
        self.assertEqual(self.state()['evaluations'], {})

    def test_files_export_and_project_copy_are_isolated(self):
        _, project = self.req(self.teacher, '/api/projects', {'action': 'create', 'name': '甲项目'})
        pid = project['projectId']
        app.PROJECT_CONTEXT.set(pid)
        app.state_put('class', {'project': '甲项目', 'published': True, 'currentStage': 5, 'groupCount': 3, 'teacherConfig': {'learnedKnowledge': '未学方程'}})
        app.PROJECT_CONTEXT.set('')
        self.assertEqual(self.req(self.student, '/api/projects', {'action': 'select', 'projectId': pid})[0], 200)
        status, upload = self.req(self.student, '/api/files', {'name': '草稿.txt', 'content': base64.b64encode('采购草稿'.encode()).decode()})
        self.assertEqual(status, 200)
        file_id = upload['file']['id']
        other = self.login(2)
        self.assertEqual(self.req(other, '/api/projects', {'action': 'select', 'projectId': pid})[0], 200)
        self.assertEqual(self.req(other, '/api/files/' + file_id)[0], 404)
        _, project2 = self.req(self.teacher, '/api/classroom/copy', {'name': '项目副本'})
        copy_id = project2['projectId']
        self.assertEqual(self.req(self.student, '/api/projects', {'action': 'select', 'projectId': copy_id})[0], 403)
        self.assertEqual(self.req(self.teacher, '/api/projects', {'action': 'select', 'projectId': copy_id})[0], 200)
        self.assertEqual(self.req(self.teacher, '/api/files/' + file_id)[0], 404)
        self.assertEqual(self.state(self.teacher).get('versions', []), [])

    def test_brief_invalidated_by_task_change_and_no_global_student_records(self):
        status, _ = self.command('config', {'brief': {'situation': '采购', 'problem': '预算', 'conditions': '100元', 'output': '方案'}, 'confirm': True})
        self.assertEqual(status, 200)
        self.assertFalse(self.state()['briefNeedsReview'])
        state = app.state_get('class'); state['teacherConfig']['finalProduct'] = '预算80元'; app.state_put('class', state)
        self.assertTrue(self.state()['briefNeedsReview'])
        self.assertNotIn('audit', self.state())
        self.assertNotIn('groupControls', self.state())

    def test_removed_join_tokens_cannot_bypass_group_login(self):
        self.assertEqual(self.req(self.student, '/api/classroom/join', {'token': 'old-token'})[0],410)

    def test_student_board_exposes_only_group_progress(self):
        status, data = self.req(self.student, '/api/class-board')
        self.assertEqual(status, 200)
        self.assertTrue(data['groups'])
        self.assertTrue(all(set(group) == {'id', 'stage', 'progress'} for group in data['groups']))

    def test_export_uses_ids_and_versions_without_names_keys_or_conversations(self):
        state = app.state_get('group:1')
        state['workspace'] = {'model': '8×10=80', 'revisionReason': '核对数量'}
        app.ensure_model_version(state, app.utc_now())
        state['product'] = {'claim': '同学甲核对计算', 'modelVersion': 'V1', 'evidenceRefs': []}
        app.state_put('group:1', state)
        app.record_event('student', 1, 'free_ai_chat', 5, '同学甲的私人对话 sk-secretnotforexport')
        _, data = self.req(self.teacher, '/api/export?format=json')
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn('同学甲', text)
        self.assertNotIn('私人对话', text)
        self.assertNotIn('sk-secretnotforexport', text)
        self.assertIn('V1', text)
        self.assertTrue(all('id' in row for row in data))

    def test_conversation_export_preserves_long_history(self):
        state = app.state_get('group:1')
        messages = [{'role': 'user', 'content': f'问题 {n}', 'time': '2026-10-28'} for n in range(30)]
        state['freeAi'] = {'conversations': [{'id': 'c1', 'messages': messages}], 'usage': 30}
        app.state_put('group:1', state)
        status, data = self.req(self.teacher, '/api/export/conversations?format=json')
        self.assertEqual(status, 200)
        self.assertEqual(data[0]['conversations'][0]['messages'], messages)
        with self.teacher.open(self.base + '/api/export/conversations?format=xlsx') as response:
            self.assertIn('spreadsheetml', response.headers['Content-Type'])
            sheet = load_workbook(io.BytesIO(response.read())).active
            self.assertEqual([row[8] for row in list(sheet.values)[1:]], [m['content'] for m in messages])
        with self.teacher.open(self.base + '/api/export?format=xlsx') as response:
            self.assertIn('spreadsheetml', response.headers['Content-Type'])
            sheet = load_workbook(io.BytesIO(response.read())).active
            self.assertEqual([cell.value for cell in sheet[1]], ['event_id', 'request_id', '时间', '匿名小组', '阶段', '事件类型', '内容'])
        self.assertEqual(self.req(self.student, '/api/export/conversations')[0], 403)

    def test_class_advance_moves_lagging_groups_without_rewinding_ahead(self):
        app.state_put('class', {'currentStage': 2, 'groupCount': 3, 'groupControls': {'1': {'stage': 1, 'hold': True}, '2': {'stage': 4}}})
        app.state_put('group:1', {'workspace': {'model': '保留已有作品'}})
        status, result = self.command('advance', {})
        self.assertEqual(status, 200)
        self.assertEqual(result.get('advanced'), [1, 3])
        self.assertEqual([self.state(self.login(n))['currentStage'] for n in range(1, 4)], [3, 4, 3])
        self.assertEqual(app.state_get('group:1')['workspace']['model'], '保留已有作品')
        self.assertFalse(app.state_get('class')['groupControls']['1']['hold'])

    def test_follow_all_only_advances_lagging_groups(self):
        state = app.state_get('class')
        state['currentStage'] = 4
        state['groupControls'] = {'1': {'stage': 2, 'hold': True}, '2': {'stage': 5}, '3': {'stage': 4, 'hold': True}}
        app.state_put('class', state)
        self.assertEqual(self.command('control', {'action': 'follow_all'})[0], 200)
        controls = app.state_get('class')['groupControls']
        self.assertEqual(controls['1']['stage'], 4)
        self.assertFalse(controls['1']['hold'])
        self.assertEqual(controls['2']['stage'], 5)
        self.assertTrue(controls['3']['hold'])

    def test_stream_returns_free_ai_answer(self):
        def upstream(state, group, prompt, history, on_delta):
            on_delta('最终答案：方案A最好，x=8，y=80。')
            return '最终答案：方案A最好，x=8，y=80。', 1, 'ok', 'mock'
        request = urllib.request.Request(self.base + '/api/ai/chat/stream', data=json.dumps({'prompt': '检查我的单位'}).encode(),
                                         headers={'Content-Type': 'application/json'})
        with mock.patch.object(app, 'ark_free_chat_stream', side_effect=upstream):
            with self.student.open(request) as response:
                text = response.read().decode()
        self.assertIn('方案A最好', text)
        events = [json.loads(line[6:]) for line in text.splitlines() if line.startswith('data: ')]
        self.assertEqual([item['type'] for item in events], ['start', 'delta', 'done'])
        self.assertEqual(events[-1]['state']['freeAi']['usage'], 1)
        self.assertEqual(events[-1]['state']['freeAi']['conversations'][0]['id'], events[-1]['conversationId'])

    def test_chat_save_failure_rolls_back_answer_quota_and_audit_together(self):
        def upstream(state, group, prompt, history, on_delta):
            on_delta('检查单位。')
            return '检查单位。', 1, 'ok', 'mock'
        with app.database() as db:
            db.execute("CREATE TRIGGER fail_chat_audit BEFORE INSERT ON ai_calls BEGIN SELECT RAISE(ABORT, 'simulated database failure'); END")
        try:
            request = urllib.request.Request(self.base + '/api/ai/chat/stream', data=json.dumps({'prompt': '检查单位'}).encode(), headers={'Content-Type': 'application/json'})
            with mock.patch.object(app, 'ark_free_chat_stream', side_effect=upstream), self.student.open(request) as response:
                events = [json.loads(line[6:]) for line in response.read().decode().splitlines() if line.startswith('data: ')]
            self.assertEqual([event['type'] for event in events], ['start', 'delta', 'error'])
            self.assertEqual(events[-1]['status'], 503)
            state = self.state()
            self.assertEqual(state['freeAi']['usage'], 0)
            self.assertEqual(state['freeAi']['conversations'], [])
            with app.database() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM ai_calls').fetchone()[0], 0)
        finally:
            with app.database() as db:
                db.execute('DROP TRIGGER fail_chat_audit')
        with mock.patch.object(app, 'ark_free_chat_stream', side_effect=upstream):
            with self.student.open(request) as response:
                self.assertIn('"type":"done"', response.read().decode())
        self.assertEqual(self.state()['freeAi']['usage'], 1)

    def test_upload_database_failure_keeps_no_partial_files_or_knowledge(self):
        files_before = set(app.UPLOAD_DIR.iterdir())
        with app.database() as db:
            db.execute("CREATE TRIGGER fail_upload_event BEFORE INSERT ON events WHEN NEW.event_type='file_upload' BEGIN SELECT RAISE(ABORT, 'simulated storage failure'); END")
        try:
            for client, name in ((self.teacher, '资料.md'), (self.student, '记录.txt')):
                with self.subTest(name=name):
                    status, data = self.req(client, '/api/files', {'name': name, 'content': base64.b64encode(b'original document').decode()})
                    self.assertEqual(status, 503, data)
                    self.assertEqual(set(app.UPLOAD_DIR.iterdir()), files_before)
            with app.database() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM files').fetchone()[0], 0)
            self.assertNotIn('资料.md', self.state()['teacherConfig'].get('knowledge', []))
        finally:
            with app.database() as db:
                db.execute('DROP TRIGGER fail_upload_event')
        self.assertEqual(self.req(self.teacher, '/api/files', {'name': '资料.md', 'content': base64.b64encode(b'original document').decode()})[0], 200)

    def test_failed_file_deletion_preserves_original_file(self):
        status, uploaded = self.req(self.teacher, '/api/files', {'name': '资料.md', 'content': base64.b64encode(b'original document').decode()})
        self.assertEqual(status, 200)
        file_id = uploaded['file']['id']
        with app.database() as db:
            stored = db.execute('SELECT stored_name FROM files WHERE id=?', (file_id,)).fetchone()[0]
            db.execute("CREATE TRIGGER fail_file_delete BEFORE DELETE ON files BEGIN SELECT RAISE(ABORT, 'simulated delete failure'); END")
        try:
            for path, method, body in (('/api/files/' + file_id, 'DELETE', None),
                                       ('/api/knowledge/remove', 'POST', {'name': '资料.md'})):
                with self.subTest(path=path):
                    self.assertEqual(self.req(self.teacher, path, body, method=method)[0], 503)
                    self.assertEqual((app.UPLOAD_DIR / stored).read_bytes(), b'original document')
                    with app.database() as db:
                        self.assertIsNotNone(db.execute('SELECT 1 FROM files WHERE id=?', (file_id,)).fetchone())
        finally:
            with app.database() as db:
                db.execute('DROP TRIGGER fail_file_delete')
        self.assertEqual(self.req(self.teacher, '/api/knowledge/remove', {'name': '资料.md'})[0], 200)
        self.assertFalse((app.UPLOAD_DIR / stored).exists())
        self.assertNotIn('资料.md', self.state()['teacherConfig'].get('knowledge', []))

    def test_slow_hint_does_not_block_saves_or_overwrite_student_work(self):
        entered, release = threading.Event(), threading.Event()
        result = []
        def upstream(*args):
            entered.set()
            release.wait(5)
            return '检查单位是否一致？', 1, 'ok'
        def ask():
            result.append(self.req(self.student, '/api/hints', {'done': '写了单位', 'issue': '预算单位', 'requestId': 'slow'}))
        with mock.patch.object(app, 'ark_hint', side_effect=upstream):
            worker = threading.Thread(target=ask); worker.start()
            try:
                self.assertTrue(entered.wait(3))
                state = self.state()
                state['workspace']['problem'] = '等待提示时继续讨论'
                self.assertEqual(self.req(self.student, '/api/state', {'state': state}, 'PUT')[0], 200)
            finally:
                release.set(); worker.join()
        self.assertEqual(result[0][0], 200)
        self.assertEqual(self.state()['workspace']['problem'], '等待提示时继续讨论')

    def test_changed_source_requires_teacher_brief_review_before_publication(self):
        from tests.test_lesson_plans import modern_plan
        self.command('config', {'brief': {'situation': '采购', 'conditions': '100元预算'}, 'confirm': True})
        body = {'plan': modern_plan(), 'selectedLesson': 1, 'revision': 0, 'className': '', 'reviewed': True}
        self.assertEqual(self.req(self.teacher, '/api/lesson-plan/publish', body)[0], 400)
        body['briefReviewed'] = True
        self.assertEqual(self.req(self.teacher, '/api/lesson-plan/publish', body)[0], 200)
        self.assertFalse(self.state()['briefNeedsReview'])


    def upload_image(self):
        import io
        from PIL import Image
        content = io.BytesIO(); Image.new('RGB', (2200, 1200), 'white').save(content, format='JPEG')
        code, result = self.req(self.student, '/api/files', {'name': '纸笔记录.jpg', 'content': base64.b64encode(content.getvalue()).decode()})
        self.assertEqual(code, 200)
        return result['file']['id']

    def test_image_recognition_scope_controls_failure_and_confirmable_transcript(self):
        image = self.upload_image()
        endpoint = '/api/ai/images/recognize'
        with mock.patch.object(app, 'ark_recognize_images', return_value='预算100元，8×10＝80') as recognize:
            self.assertEqual(self.req(self.login(2), endpoint, {'imageFileIds': [image]})[0], 400)
            self.assertEqual(self.req(self.student, endpoint, {'imageFileIds': [image]*4})[0], 400)
            self.assertFalse(recognize.called)
            self.assertEqual(self.req(self.student, endpoint, {'imageFileIds': [image]})[1]['text'], '预算100元，8×10＝80')
            self.assertEqual(self.state()['freeAi']['usage'], 1)
            self.assertEqual(self.state()['workspace'], {}, '识别不能自动改写学生数学记录')
        before = self.state()['freeAi']['usage']
        with mock.patch.object(app, 'ark_recognize_images', side_effect=app.UpstreamServiceError('稍后重试', 502)):
            self.assertEqual(self.req(self.student, endpoint, {'imageFileIds': [image]})[0], 502)
        self.assertEqual(self.state()['freeAi']['usage'], before)
        self.command('ai-access', {'group': 1, 'enabled': False})
        with mock.patch.object(app, 'ark_recognize_images') as recognize:
            self.assertEqual(self.req(self.student, endpoint, {'imageFileIds': [image]})[0], 409)
            self.assertFalse(recognize.called)

    def test_image_chat_forwards_pixels_to_vision_and_keeps_only_scoped_file_references(self):
        import io
        from PIL import Image
        image = self.upload_image()
        captured = []
        def respond(request, **kwargs):
            captured.append(json.loads(request.data))
            return io.BytesIO(json.dumps({'choices': [{'message': {'content': '请核对图中的单位。'}}]}).encode())
        with mock.patch.dict(os.environ, {'ARK_API_KEY': 'unit-test-only'}), mock.patch.object(app, 'ARK_VISION_MODEL', 'test-vision'), mock.patch.object(app.urllib.request, 'urlopen', side_effect=respond):
            code, result = self.req(self.student, '/api/ai/chat', {'prompt': '读一下图中的单位', 'imageFileIds': [image]})
        self.assertEqual(code, 200)
        self.assertEqual(captured[0]['model'], 'test-vision')
        self.assertEqual(captured[0]['thinking']['type'], 'disabled')
        content = captured[0]['messages'][-1]['content']
        url = next(item['image_url']['url'] for item in content if item['type'] == 'image_url')
        with Image.open(io.BytesIO(base64.b64decode(url.split(',')[1]))) as resized:
            self.assertLessEqual(max(resized.size), 1800)
        saved = self.state()['freeAi']['conversations'][0]['messages'][0]
        self.assertEqual(saved['files'][0]['id'], image)
        self.assertNotIn('data:image', json.dumps(self.state()))
        self.assertEqual(self.req(self.student, '/api/files/'+image, method='DELETE')[0], 409)
        with mock.patch.object(app, 'ark_free_chat') as upstream:
            self.assertEqual(self.req(self.login(2), '/api/ai/chat', {'prompt': '读图', 'imageFileIds': [image]})[0], 400)
            self.assertFalse(upstream.called)

    def test_image_ocr_uses_visual_payload_without_reasoning(self):
        import io
        requests = []
        def respond(request, **kwargs):
            requests.append(json.loads(request.data))
            return io.BytesIO(json.dumps({'choices': [{'message': {'content': '100元'}}]}).encode())
        with mock.patch.dict(os.environ, {'ARK_API_KEY': 'unit-test-only'}), mock.patch.object(app.urllib.request, 'urlopen', side_effect=respond):
            self.assertEqual(app.ark_recognize_images(['data:image/jpeg;base64,unit']), '100元')
        self.assertEqual(requests[0]['model'], app.ARK_VISION_MODEL)
        self.assertEqual(requests[0]['thinking'], {'type': 'disabled'})
        self.assertEqual(requests[0]['messages'][1]['content'][1]['type'], 'image_url')


if __name__ == '__main__':
    unittest.main()
