"""Focused regression for project scaffolds and saved-work feedback."""
import copy
import json
import unittest
from unittest import mock

import platform_server as app
import learning_support as support
from tests.test_classroom import ClassroomTest


class SupportTest(unittest.TestCase):
    setUpClass = classmethod(ClassroomTest.setUpClass.__func__)
    tearDownClass = classmethod(ClassroomTest.tearDownClass.__func__)
    setUp = ClassroomTest.setUp
    req = ClassroomTest.req
    login = ClassroomTest.login
    state = ClassroomTest.state
    command = ClassroomTest.command
    upload_image = ClassroomTest.upload_image

    def save_model(self, text='x+y=12', files=None):
        state = self.state()
        state['workspace'].update(variables='x、y分别表示两种数量', relation=text, model=text,
                                  constraints='数量是非负整数', modelFiles=files or [])
        status, result = self.req(self.student, '/api/state', {'state': state}, 'PUT')
        self.assertEqual(status, 200, result)
        return next(item for item in result['state']['workFeedback']['targets'] if item['key'] == 'model')

    def review(self, target, client=None):
        return self.req(client or self.student, '/api/ai/work-review',
                        {key: target[key] for key in ('key', 'fingerprint')})

    def test_shared_rules_and_real_task_context(self):
        state = self.state()
        state.update(project='校园测量', currentStage=3, briefNeedsReview=False, taskBrief={'conditions':'实际长度至少2米', 'confirmed':True},
                     currentLesson={'projectInfo':{'knownInformation':'图上与实际的比例为1:4', 'drivingQuestion':'怎样画比例图？'}},
                     teacherConfig={'stageTasks':{'3':{'goal':'画图并检查换算'}}, 'knowledge':[]})
        with mock.patch.object(app, 'knowledge_context', return_value=('', [])), mock.patch.object(app, 'knowledge_image_urls', return_value=[]):
            messages = app.ark_free_messages(state, 1, '帮我检查比例', [])
            self.assertIn(support.TEACHING_RULE, messages[0]['content'])
            self.assertIn('实际长度至少2米', messages[0]['content'])
            self.assertIn('图上与实际的比例为1:4', messages[0]['content'])
            self.assertIn('画图并检查换算', messages[0]['content'])
            state['_assistant'] = 'interdisciplinary'
            self.assertIn(support.TEACHING_RULE, app.ark_free_messages(state, 1, '比例图的设计', [])[0]['content'])
        self.assertEqual(support.stage_help(state)['goal'], '画图并检查换算')
        self.assertNotEqual(support.stage_help(state)['questions'], support.stage_help(dict(state, currentStage=2))['questions'])
        state['briefNeedsReview'] = True
        self.assertEqual(app.project_charter(state)['简明任务说明'], {})
        self.assertIn('图上与实际的比例为1:4', json.dumps(app.project_charter(state), ensure_ascii=False))

    def test_feedback_number_matches_saved_model_after_an_unreviewed_version(self):
        self.save_model()
        target = self.save_model('x+y=14')
        self.assertEqual(target['version'], 2)
        with mock.patch.object(app, 'ark_free_chat', return_value=('先核对本版的数量关系。', 1, 'ok', 'mock')):
            status, result = self.review(target)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['review']['version'], 2)

    def test_review_uses_saved_images_and_preserves_versions_and_student_work(self):
        file_id = self.upload_image()
        first = self.save_model(files=[file_id])
        before = self.state()

        def answer(state, group, prompt, history):
            self.assertEqual(group, 1)
            self.assertEqual(len(state['_studentImageUrls']), 1)
            self.assertIn('x+y=12', prompt)
            self.assertTrue(state['_workReview'])
            return '已符合：变量明确。需修改：补充单位。下一步：自己核对单位。', 1, 'ok', 'mock'

        with mock.patch.object(app, 'ark_free_chat', side_effect=answer) as upstream:
            status, result = self.review(first)
            self.assertEqual(status, 200, result)
            self.assertEqual(result['review']['version'], 1)
            self.assertEqual(self.review(first)[0], 200)
            self.assertEqual(upstream.call_count, 1)
        after = self.state()
        for key in ('workspace', 'versions', 'evidence', 'stageSubmitted', '_revision'):
            self.assertEqual(before.get(key), after.get(key))
        second = self.save_model('x+y=14', [file_id])
        self.assertEqual(second['version'], 2)
        with mock.patch.object(app, 'ark_free_chat', return_value=('已改进单位，下一步核对等量关系。', 1, 'ok', 'mock')) as upstream:
            self.assertEqual(self.review(second)[0], 200)
            self.assertIn('上一版反馈', upstream.call_args.args[2])
            self.assertIn('补充单位', upstream.call_args.args[2])
        self.assertEqual([item['version'] for item in self.state()['workFeedback']['items']], [1, 2])
        self.assertEqual(len(self.state()['versions']), 2)

    def test_review_failure_teacher_pause_and_other_group_do_not_lose_work(self):
        target = self.save_model()
        saved = copy.deepcopy(self.state()['workspace'])
        with mock.patch.object(app, 'ark_free_chat', return_value=(None, 1, 'timeout', 'mock')):
            status, result = self.review(target)
            self.assertEqual(status, 502, result)
        self.assertEqual(self.state()['workspace'], saved)
        self.assertEqual(self.state()['workFeedback']['items'], [])
        with mock.patch.object(app, 'ark_free_chat') as upstream:
            self.assertEqual(self.review(target, self.login(2))[0], 400)
            config = app.state_get('class'); config['aiOpen'] = False; app.state_put('class', config)
            self.assertEqual(self.review(target)[0], 409)
            upstream.assert_not_called()

    def test_stale_review_cannot_overwrite_or_label_a_newer_version(self):
        target = self.save_model()

        def answer(*args):
            self.save_model('x+y=15')
            return '这是旧版的反馈。', 1, 'ok', 'mock'

        with mock.patch.object(app, 'ark_free_chat', side_effect=answer):
            self.assertEqual(self.review(target)[0], 409)
        state = self.state()
        self.assertEqual(state['workspace']['model'], 'x+y=15')
        self.assertEqual(state['workFeedback']['items'], [])

    def test_evidence_revision_is_separate_from_manual_verification(self):
        state = self.state()
        state['evidence'] = [{'type':'测量', 'text':'测得长度80厘米', 'stage':4, 'verified':False, 'file':None}]
        self.assertEqual(self.req(self.student, '/api/state', {'state':state}, 'PUT')[0], 200)
        state = self.state(); target = next(item for item in state['workFeedback']['targets'] if item['key'].startswith('evidence:'))
        with mock.patch.object(app, 'ark_free_chat', return_value=('请记录测量单位和方法。', 1, 'ok', 'mock')):
            self.assertEqual(self.review(target)[0], 200)
        state = self.state(); self.assertFalse(state['evidence'][0]['verified'])
        state['evidence'][0]['verified'] = True
        self.assertEqual(self.req(self.student, '/api/state', {'state':state}, 'PUT')[0], 200)
        same = next(item for item in self.state()['workFeedback']['targets'] if item['key'] == target['key'])
        self.assertEqual(same['fingerprint'], target['fingerprint'])
        self.assertTrue(same['reviewed'])
        state = self.state(); state['evidence'][0]['text'] = '复测长度81厘米'
        self.assertEqual(self.req(self.student, '/api/state', {'state':state}, 'PUT')[0], 200)
        latest = next(item for item in self.state()['workFeedback']['targets'] if item['key'] == target['key'])
        self.assertEqual(latest['version'], 2)
        self.assertFalse(latest['reviewed'])

    def test_document_feedback_reads_only_owned_file_content(self):
        import base64
        _, uploaded = self.req(self.student, '/api/files', {'name':'测量记录.txt', 'content':base64.b64encode('实际长度80厘米'.encode()).decode()})
        target = self.save_model(files=[uploaded['file']['id']])
        with mock.patch.object(app, 'ark_free_chat', return_value=('请检查图上尺寸和单位。', 1, 'ok', 'mock')) as upstream:
            self.assertEqual(self.review(target)[0], 200)
            self.assertIn('实际长度80厘米', upstream.call_args.args[2])
        forged = self.state(); forged['workFeedback']['items'] = [{'answer':'伪造评价'}]
        self.assertEqual(self.req(self.student, '/api/state', {'state':forged}, 'PUT')[0], 200)
        self.assertNotIn('伪造评价', json.dumps(self.state()['workFeedback'], ensure_ascii=False))

    def test_review_requests_skip_unrelated_knowledge_documents(self):
        with mock.patch.object(app, 'ark_knowledge_documents') as documents:
            self.assertEqual(app.ark_document_request({'_workReview':True}, 1, '评价作品', [], False), (None, []))
            documents.assert_not_called()

    def test_review_uses_artifact_stage_and_updates_after_task_change(self):
        self.save_model()
        config = app.state_get('class')
        config['teacherConfig']['stageTasks'] = {'3': {'goal': '检查等量关系'}, '5': {'goal': '总结反思'}}
        app.state_put('class', config)
        target = self.state()['workFeedback']['targets'][-1]
        with mock.patch.object(app, 'ark_free_chat', return_value=('请检查单位', 1, 'ok', 'mock')) as upstream:
            self.assertEqual(self.review(target)[0], 200)
            context = app.free_ai_context(upstream.call_args.args[0], 1)
            self.assertIn('检查等量关系', context)
            self.assertNotIn('总结反思', context)
        config['teacherConfig']['stageTasks']['3']['goal'] = '检查定义域'
        app.state_put('class', config)
        self.assertFalse(self.state()['workFeedback']['targets'][-1]['reviewed'])

    def test_product_review_tracks_chosen_evidence_and_outcome(self):
        state = self.state()
        state['evidence'] = [{'text': '测量长度82厘米'}, {'text': '无关测量'}]
        state = self.req(self.student, '/api/state', {'state': state}, 'PUT')[1]['state']
        state['product'] = {'claim': '符合要求', 'evidenceRefs': [state['evidence'][0]['id']]}
        state = self.req(self.student, '/api/state', {'state': state}, 'PUT')[1]['state']
        target = state['workFeedback']['targets'][-1]
        with mock.patch.object(app, 'ark_free_chat', return_value=('检查测量方法', 1, 'ok', 'mock')) as upstream:
            self.assertEqual(self.review(target)[0], 200)
            prompt = upstream.call_args.args[2]
            self.assertIn('测量长度82厘米', prompt)
            self.assertNotIn('无关测量', prompt)
        state['evidence'][0]['text'] = '复测长度81厘米'
        state = self.req(self.student, '/api/state', {'state': state}, 'PUT')[1]['state']
        updated = state['workFeedback']['targets'][-1]
        self.assertFalse(updated['reviewed'])
        state['workspace']['problem'] = '能否放下？'
        state = self.req(self.student, '/api/state', {'state': state}, 'PUT')[1]['state']
        self.assertNotEqual(updated['fingerprint'], state['workFeedback']['targets'][-1]['fingerprint'])

    def test_teacher_removal_cleans_group_screenshot_and_preserves_knowledge(self):
        file_id = self.upload_image()
        state = self.state()
        state['mathTools'] = {'screenshots': [{'id': file_id}], 'note': '保留'}
        self.assertEqual(self.req(self.student, '/api/state', {'state': state}, 'PUT')[0], 200)
        config = app.state_get('class')
        with app.database() as db:
            name = db.execute('SELECT original_name FROM files WHERE id=?', (file_id,)).fetchone()[0]
        config['teacherConfig']['knowledge'] = [name]
        app.state_put('class', config)
        self.assertEqual(self.req(self.teacher, '/api/files/' + file_id, method='DELETE')[0], 200)
        self.assertEqual(self.state()['mathTools'], {'screenshots': [], 'note': '保留'})
        self.assertEqual(app.state_get('class')['teacherConfig']['knowledge'], [name])

    def test_missing_screenshot_cannot_break_future_reviews(self):
        state = self.state()
        state['mathTools'] = {'screenshots': [{'id': 'missing'}]}
        self.assertEqual(self.req(self.student, '/api/state', {'state': state}, 'PUT')[0], 400)
        self.assertFalse(self.state().get('mathTools', {}).get('screenshots'))

    def test_project_switch_rejects_old_tab_even_at_same_revision(self):
        for name in ('甲项目', '乙项目'):
            _, project = self.req(self.teacher, '/api/projects', {'action': 'create', 'name': name})
            app.PROJECT_CONTEXT.set(project['projectId'])
            app.state_put('class', {'project': name, 'published': True, 'currentStage': 5})
            app.PROJECT_CONTEXT.set('')
            self.assertEqual(self.req(self.student, '/api/projects', {'action': 'select', 'projectId': project['projectId']})[0], 200)
            if name == '甲项目':
                stale = self.state()
        current = self.state()
        self.assertEqual(stale['_revision'], current['_revision'])
        stale.setdefault('workspace', {})['problem'] = '甲项目的内容'
        status, result = self.req(self.student, '/api/state', {'state': stale}, 'PUT')
        self.assertEqual(status, 409)
        self.assertEqual(result['code'], 'context_changed')
        self.assertEqual(self.state().get('workspace'), current.get('workspace'))

    def test_legacy_records_without_ids_still_load_with_a_product(self):
        state = {'currentStage': 5, 'product': {'claim': '初步结论'}, 'evidence': [{'text': '旧记录'}]}
        self.assertEqual(support.targets(state)[0]['content']['引用证据'], [])
