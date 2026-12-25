#!/usr/bin/env python3

import unittest

from warnet.process import stream_command


class ProcessTest(unittest.TestCase):
    def test_stream_command_output_is_read_as_utf8(self):
        # U+0141 in UTF-8, then a byte that is not valid UTF-8
        self.assertTrue(stream_command("printf '\\305\\201 \\377\\n'"))

        with self.assertRaises(Exception) as context:
            stream_command("printf '\\305\\201 \\377\\n'; exit 1")
        self.assertEqual(str(context.exception), "\u0141 \ufffd\n")


if __name__ == "__main__":
    unittest.main()
