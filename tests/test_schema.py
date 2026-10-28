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


if __name__ == "__main__":
    unittest.main()
