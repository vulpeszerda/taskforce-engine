"""body 검증의 문자열 길이(issue #96)와 검사하지 않는 키워드 찾기."""
import unittest

from taskforce.schema import unsupported, validate

S = {"type": "object", "required": ["text"],
     "properties": {"text": {"type": "string", "minLength": 2, "maxLength": 5}}}


class Length(unittest.TestCase):
    def test_within_limits(self):
        self.assertEqual(validate({"text": "abc"}, S), [])

    def test_too_long(self):
        errs = validate({"text": "abcdef"}, S)
        self.assertEqual(len(errs), 1)
        self.assertIn("body.text", errs[0])
        self.assertIn("5자 이하", errs[0])

    def test_too_short(self):
        self.assertIn("2자 이상", validate({"text": "a"}, S)[0])

    def test_length_ignored_for_non_strings(self):
        self.assertEqual(validate([1, 2, 3], {"maxLength": 1}), [])


class Unsupported(unittest.TestCase):
    def test_lists_unchecked_keywords_with_path(self):
        s = {"$schema": "x", "type": "object", "additionalProperties": False, "description": "d",
             "properties": {"tags": {"type": "array", "maxItems": 3, "items": {"type": "string", "pattern": "^a"}}}}
        self.assertEqual(unsupported(s), ["body: additionalProperties", "body.tags: maxItems", "body.tags[]: pattern"])

    def test_supported_schema_has_none(self):
        self.assertEqual(unsupported(S), [])
        self.assertEqual(unsupported(None), [])


class CorePackProse(unittest.TestCase):
    """사람용 글은 title·body로 오므로 코어 팩 스키마가 data에 요구하지 않는다(issue #158)."""
    PROSE = {"improve": None, "report": "Leader", "engine-issue": "DV", "audit-request": "AU", "design-request": "AR"}

    def test_prose_kinds_accept_empty_data(self):
        import glob, json, os
        packs = os.path.join(os.path.dirname(__file__), "..", "taskforce", "packs")
        seen = 0
        for kind, pack in self.PROSE.items():
            for p in glob.glob(os.path.join(packs, pack or "*", "schemas", f"{kind}.json")):
                with open(p) as f:
                    self.assertEqual(validate({}, json.load(f)), [], p)
                seen += 1
        self.assertGreaterEqual(seen, 10)

    def test_leader_decision_prose_optional(self):
        """decision의 question·recommendation·reasons는 필수가 아니고 reasons는 목록도 된다(issue #166)."""
        import json, os
        p = os.path.join(os.path.dirname(__file__), "..", "taskforce", "packs", "Leader", "schemas", "decision.json")
        with open(p) as f:
            s = json.load(f)
        self.assertEqual(validate({}, s), [])
        self.assertEqual(validate({"reasons": ["a", "b"]}, s), [])
        self.assertEqual(validate({"reasons": "a"}, s), [])
        self.assertTrue(validate({"reasons": 1}, s))

    def test_ln_signal_subject_optional(self):
        """signal의 subject는 title과 겹쳐 필수가 아니다 — 기계용 type만 필수(issue #178)."""
        import json, os
        p = os.path.join(os.path.dirname(__file__), "..", "taskforce", "packs", "LN", "schemas", "signal.json")
        with open(p) as f:
            s = json.load(f)
        self.assertEqual(validate({"type": "result"}, s), [])
        self.assertTrue(validate({}, s))
        self.assertTrue(validate({"type": "other"}, s))

    def test_any_of_required(self):
        """anyOf: 하위 스키마 중 하나라도 통과하면 통과, 모두 실패하면 오류를 한 줄로 묶는다(issue #454)."""
        from taskforce.schema import unsupported
        s = {"type": "object", "required": [],
             "anyOf": [{"required": ["issue"]}, {"required": ["directive"]}],
             "properties": {"issue": {"type": "integer"}, "directive": {"type": "string"}}}
        self.assertEqual(validate({"issue": 12}, s), [])
        self.assertEqual(validate({"directive": "LEADER-1"}, s), [])
        errs = validate({}, s)
        self.assertEqual(errs, ["body: 다음 중 하나를 만족해야 해요 — body.issue: 필수 필드예요 / body.directive: 필수 필드예요"])
        self.assertTrue(validate({"issue": "12"}, s))  # properties 검사는 그대로
        self.assertEqual(unsupported(s), [])
        self.assertEqual(unsupported({"anyOf": [{"pattern": "x"}]}), ["body.anyOf[0]: pattern"])


if __name__ == "__main__":
    unittest.main()
