import unittest

from app.services.pdf_generator import generate_pdf_bytes


class InMemoryPdfGenerationTests(unittest.TestCase):
    def test_pdf_is_created_in_memory_with_expected_signature(self):
        result = generate_pdf_bytes("Security test", ["1. Describe a test question."])
        self.assertTrue(result.startswith(b"%PDF-"))
        self.assertTrue(result.endswith(b"%%EOF\n") or b"%%EOF" in result[-32:])


if __name__ == "__main__":
    unittest.main()
