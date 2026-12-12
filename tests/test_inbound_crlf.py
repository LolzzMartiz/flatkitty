import unittest

from app import inbound


class CrlfHeaderEnd(unittest.TestCase):
    def test_crlf_mail_with_big_body_is_not_treated_as_headers(self):
        raw = (b"From: a@example.com\r\nTo: b@example.com\r\nSubject: s\r\n\r\n" + b"x" * (70 * 1024))
        inbound._check_complexity(raw)  # must not raise 413 "headers too large"

    def test_huge_crlf_header_block_is_refused(self):
        raw = b"X-A: " + b"y" * (inbound.MAX_HEADER_BYTES + 10) + b"\r\n\r\nbody"
        with self.assertRaises(Exception):
            inbound._check_complexity(raw)
