import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import pymupdf as fitz

from app.services.extractor import (
    extract_questions, extract_questions_from_bytes,
    extract_questions_from_text, extract_questions_with_diagnostics_from_bytes,
)


class ExtractedQuestionReferenceTests(unittest.TestCase):
    def test_questions_get_unique_ids_and_page_references(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "questions.pdf"
            document = fitz.open()
            page = document.new_page()
            page.insert_text(
                (72, 72),
                "1. Explain how evaporation changes the water cycle.\n"
                "2. Describe how condensation forms clouds.",
            )
            document.save(path)
            document.close()

            _, questions = extract_questions(str(path))

        self.assertEqual(len(questions), 2)
        self.assertNotEqual(questions[0]["question_id"], questions[1]["question_id"])
        self.assertEqual(questions[0]["source_reference"]["kind"], "page")
        self.assertEqual(questions[0]["source_reference"]["location"], 1)

    def test_explicit_topic_heading_is_attached_to_following_questions(self):
        raw = "[SLIDE 1]\nUnit 1: Algebra\n1. Solve the equation x + 2 = 4.\n2. Factor the polynomial x squared plus 2x.\n[SLIDE 2]\nChapter 3 - Geometry\n3. Find the area of the rectangle."
        with patch("app.services.extractor.extract_document", return_value=raw):
            _, questions = extract_questions("sample.pptx")
        self.assertEqual([q["topic"] for q in questions], ["Algebra", "Algebra", "Geometry"])
        self.assertEqual(questions[1]["source_reference"]["source_number"], 2)

    def test_unicode_unit_heading_is_topic_context_not_previous_question_text(self):
        raw = ("[PAGE 1]\nUNIT I – DATA STRUCTURES BASICS\n"
               "1. Define a stack.\n2. Explain queue operations.\n"
               "UNIT II – TREES AND GRAPHS\n3. Compare trees and graphs.")
        _, questions = extract_questions_from_text(raw)
        self.assertEqual([q["topic"] for q in questions],
                         ["DATA STRUCTURES BASICS", "DATA STRUCTURES BASICS", "TREES AND GRAPHS"])
        self.assertNotIn("UNIT II", questions[1]["text"])

    def test_pdf_bytes_extraction_does_not_require_plaintext_file(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "Unit 1: Algebra\n1. Explain a linear equation.")
        data = document.tobytes()
        document.close()
        raw, questions = extract_questions_from_bytes(data, "source.pdf")
        self.assertIn("Explain a linear equation", raw)
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]["topic"], "Algebra")

    def test_diagnostics_preserve_options_and_subquestions_without_splitting_them(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72),
            "1. Compare the two structures.\n"
            "   (a) Explain their operations.\n"
            "   (b) Give one example.\n"
            "   A. first option\n   B. second option\n"
            "2. Design a solution using the first structure.")
        data = document.tobytes()
        document.close()
        _, questions, report = extract_questions_with_diagnostics_from_bytes(data, "layout.pdf")
        self.assertEqual([q["source_number"] for q in questions], [1, 2])
        self.assertIn("(a) Explain their operations", questions[0]["text"])
        self.assertIn("B. second option", questions[0]["text"])
        self.assertEqual(report["pages_processed"], 1)
        self.assertEqual(report["candidate_questions"], 2)
        self.assertEqual(report["accepted_questions"], 2)
        self.assertEqual(report["rejected_candidates"], 0)

    def test_scanned_page_is_reported_as_requiring_ocr(self):
        source = fitz.open()
        page = source.new_page()
        page.insert_text((72, 72), "1. Explain this text question.")
        pix = page.get_pixmap()
        scanned = fitz.open()
        scanned_page = scanned.new_page()
        scanned_page.insert_image(scanned_page.rect, stream=pix.tobytes("png"))
        source.insert_pdf(scanned)
        data = source.tobytes()
        source.close()
        scanned.close()
        _, questions, report = extract_questions_with_diagnostics_from_bytes(data, "scanned.pdf")
        self.assertEqual(len(questions), 1)
        self.assertEqual(report["ocr_required_pages"], [2])
        self.assertIn("requires OCR", report["pages"][1]["failure_reasons"][0])

    def test_multi_column_pdf_is_reconstructed_columnwise_and_reported(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_textbox(fitz.Rect(50, 60, 280, 110),
                            "1. Explain the first topic.\n2. Compare the first structures.")
        page.insert_textbox(fitz.Rect(320, 60, 550, 110),
                            "3. Explain the second topic.\n4. Compare the second structures.")
        data = document.tobytes()
        document.close()
        _, questions, report = extract_questions_with_diagnostics_from_bytes(data, "columns.pdf")
        self.assertEqual([q["source_number"] for q in questions], [1, 2, 3, 4])
        self.assertTrue(report["pages"][0]["multi_column_suspected"])
        self.assertIn("reconstructed by column", report["pages"][0]["failure_reasons"][0])

    def test_duplicate_question_body_is_reported_even_with_different_number(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "1. Explain the same topic clearly.\n2. Explain the same topic clearly.")
        data = document.tobytes()
        document.close()
        _, _, report = extract_questions_with_diagnostics_from_bytes(data, "duplicates.pdf")
        self.assertEqual(report["duplicates"], 1)


if __name__ == "__main__":
    unittest.main()
