import unittest

from src.core.parsing import parse_int_tuple, parse_str_tuple


class ParsingHelperTests(unittest.TestCase):
    def test_parse_int_tuple_accepts_strings_and_iterables(self) -> None:
        self.assertEqual(parse_int_tuple("3, 4, bad, 0"), (3, 4, 0))
        self.assertEqual(parse_int_tuple([1, "2", "x", ""]), (1, 2))

    def test_parse_int_tuple_rejects_non_sequences(self) -> None:
        self.assertEqual(parse_int_tuple(None), ())
        self.assertEqual(parse_int_tuple({"level": 3}), ())

    def test_parse_str_tuple_trims_and_filters_empty_values(self) -> None:
        self.assertEqual(parse_str_tuple("a, b,, c "), ("a", "b", "c"))
        self.assertEqual(parse_str_tuple(["a", "", 123]), ("a", "123"))


if __name__ == "__main__":
    unittest.main()
