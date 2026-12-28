import unittest

from runner.observation import missing_text, ready_reason


class ObservationAlternativesTests(unittest.TestCase):
    result = "any_of:未能识别到题目|未识别到题目|未识别到当前题目|判题失败"

    def test_one_choice_is_enough_but_other_entries_are_required(self):
        for label in ("未能识别到题目", "未识别到题目", "未识别到当前题目，请重新拍照", "判题失败"):
            with self.subTest(label=label):
                self.assertEqual(missing_text(label, [self.result, "示例"]), ["示例"])
                self.assertEqual(missing_text(label, ["未提交", "示例"]), ["未提交", "示例"])
                self.assertEqual(missing_text(label, ["未识别到题目|判题失败"]), ["未识别到题目|判题失败"])

    def test_normalization_and_exact_mode(self):
        self.assertEqual(missing_text("判题 失败", [self.result]), [])
        self.assertEqual(missing_text("判题 失败", [self.result], "exact"), [self.result])
        self.assertEqual(missing_text("判题失败", [self.result], "exact"), [])
        self.assertEqual(missing_text("第12题", ["any_of:1|2"]), ["any_of:1|2"])

    def test_malformed_choices_never_pass(self):
        for item in ("any_of:失败", "any_of:|失败", "any_of:失败| ", "any_of:失败||成功"):
            for mode in ("normalized", "exact"):
                self.assertEqual(missing_text("失败", [item], mode), [item])

    def test_requires_visible_feedback_on_a_settled_page(self):
        for text in ("网络错误", "作业处理失败", "上传失败", "还未提交", "题目批改中",
                     "Tapped 判题失败", "加载中 判题失败",
                     'Screen 414x896 pt\ne1 text "判题失败" @1,900 90x30'):
            with self.subTest(text=text):
                self.assertTrue(ready_reason(text, [self.result]))
