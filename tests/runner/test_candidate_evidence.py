import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.engine import TestRun
from runner.goal_evidence import evaluate, incomplete
from runner.model import TestCase
from runner.observation import loading, target_arguments


EMPTY = 'Screen 414x896 pt @2x · 0 elements (+28 below)'
COURSE = '面授多作业_配置【1123-1】'
TAP = {'target': {'text': COURSE}}


class CandidateEvidenceTests(unittest.TestCase):
    def test_ocr_search_uses_current_visible_ref(self):
        class Phone:
            scrolled = False
            clicked = False
            frames = 0

            def call(self, tool, args):
                if tool == 'scroll':
                    self.scrolled = True
                    return {'text': 'Scrolled down'}
                if tool == 'tap':
                    self.clicked = args
                    return {'text': 'Tapped'}
                if self.clicked:
                    return {'text': 'e1 header "课程详情"'}
                if not self.scrolled:
                    return {'text': 'e1 header "全部课程"\ne2 text "其他课程"'}
                if not args.get('ocr'):
                    return {'text': EMPTY}
                self.frames += 1
                return {'text': EMPTY + f'\no{self.frames} text "{COURSE}" @100,340 200x22'}

        case = TestCase.from_mapping(dict(id='ocr', title='课程', app='demo', steps=[
            dict(id='list', tool='look'),
            dict(id='find', tool='scroll', args={'direction': 'down'}, timeout=1),
            dict(id='verify', tool='look', args={'ocr': True}, expect_text=[COURSE]),
            dict(id='open', tool='tap', args=TAP, expect_text=['课程详情'], timeout=1),
        ], final_expect_text=['课程详情']))
        phone = Phone()
        with tempfile.TemporaryDirectory() as tmp:
            run = TestRun(case, Path(tmp), Path(tmp), phone)
            with patch.object(run, '_pause'):
                self.assertEqual(run.run(manage_daemon=False).result, 'PASS')
        self.assertGreaterEqual(phone.frames, 3)
        self.assertEqual(phone.clicked, {'target': {'ref': f'o{phone.frames}'}})
        self.assertEqual(case.steps[-1].args, {'target': {'text': COURSE}})

    def test_ocr_rejects_ambiguity_and_ignores_offscreen_rows(self):
        self.assertTrue(loading(EMPTY))
        row = f' text "{COURSE}" @12,300 220x20'
        page = EMPTY + '\no1' + row + '\no2' + row
        with self.assertRaisesRegex(AssertionError, 'ambiguous'):
            target_arguments(TAP, page, 'normalized')
        self.assertEqual(target_arguments(TAP, page + '\ne1' + row, 'normalized'), TAP)
        page = EMPTY + '\no3' + row + '\no4' + row.replace('300', '1000')
        self.assertEqual(target_arguments(TAP, page, 'normalized'), {'target': {'ref': 'o3'}})

    def test_modal_needs_direct_tap_and_new_content(self):
        goals = [dict(id='camera', expect_text=['示例']),
                 dict(id='guide', via='示例', from_goal='camera', expect_text=['手机竖屏对齐四角'])]
        camera = 'e1 button "示例" @342,104 59x22'
        modal = camera + '\ne2 text "手机竖屏对齐四角" @143,493 120x22'
        before = ('camera', 'look', {}, camera)
        tap = ('open', 'tap', {'target': {'text': '示例'}}, '')
        after = ('guide', 'look', {}, modal)
        self.assertFalse(incomplete(evaluate(goals, [before, tap, after])))
        self.assertTrue(incomplete(evaluate(goals, [before, after])))
        self.assertTrue(incomplete(evaluate(goals, [after, tap, after])))
        self.assertTrue(incomplete(evaluate(goals, [before, tap, before])))
