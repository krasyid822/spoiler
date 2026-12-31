import json
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import generate_ai_blog_prompt


SCRIPT = Path(__file__).with_name("publish_ai_blog_result.py")
SPEC = importlib.util.spec_from_file_location("publish_ai_blog_result", SCRIPT)
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)


def valid_payload():
    return {
        "title": "Contoh Artikel yang Rapi",
        "description": "Pembahasan ringkas mengenai korelasi dari data mentah.",
        "categories": ["analisis"],
        "tags": ["contoh"],
        "content": (
            "Pembuka artikel [1] [2] yang menjelaskan konteks dan kesimpulan utama dengan cukup rinci.\n\n"
            "## Latar Belakang\n\n"
            + "Uraian yang mengembangkan konteks dan bukti secara hati-hati. " * 70
            + "\n\n## Korelasi\n\n"
            + "Analisis hubungan antar gagasan beserta batasan kesimpulannya. " * 70
        ),
        "sources": [
            {"title": "Sumber Satu", "url": "https://example.org/source-one"},
            {"title": "Sumber Dua", "url": "https://example.net/source-two"},
        ],
        "source_items": ["ide pertama"],
        "duplicate_decisions": [],
    }


def validate(payload, readme, posts=None):
    with tempfile.TemporaryDirectory() as directory:
        posts_path = Path(directory) / "posts"
        posts_path.mkdir()
        if posts:
            for name, content in posts.items():
                (posts_path / name).write_text(content, encoding="utf-8")
        return publisher.validate_payload(payload, readme, posts_path)


class PublishResultTests(unittest.TestCase):
    def test_prompt_assigns_clarification_chat_to_external_ai(self):
        self.assertIn("AI eksternal dalam sesi chat", generate_ai_blog_prompt.AI_SESSION_GUIDANCE)
        self.assertIn("runner hanya menerima JSON final", generate_ai_blog_prompt.AI_SESSION_GUIDANCE)

    def test_generated_prompt_requires_escaping_quotes_and_newlines_in_json_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            readme_path = root / "README.md"
            output_path = root / "ai-blog-prompt.md"
            readme_path.write_text("- item sumber\n" + "konteks tambahan " * 130, encoding="utf-8")
            with (
                patch.object(generate_ai_blog_prompt, "README_PATH", readme_path),
                patch.object(generate_ai_blog_prompt, "OUTPUT_PATH", output_path),
            ):
                generate_ai_blog_prompt.main()

            prompt = output_path.read_text(encoding="utf-8")
            self.assertIn(r"escape tanda kutip ganda sebagai `\"`", prompt)
            self.assertIn(r"baris baru sebagai `\n`", prompt)
            self.assertIn(r'{"content":"Pilih \"waktu\", \"kesehatan\", lalu lanjutkan.","source_items":["Contoh \"waktu\", \"kesehatan\""]}', prompt)
            self.assertIn("Escape tanda kutip juga saat setelahnya ada koma", prompt)
            self.assertIn("Jangan memecah satu unit README menjadi beberapa elemen `source_items`", prompt)
            self.assertIn("jangan menghapus backslash sebelum tanda kutip di dalam nilai", prompt)
            self.assertIn("seluruh teks di antaranya adalah satu unit/topik", prompt)

    def test_duplicate_prompt_requires_interactive_resolution(self):
        guidance = generate_ai_blog_prompt.duplicate_guidance(
            [{"item": "repeat this", "occurrences": 2, "previously_processed": False}]
        )
        self.assertIn("wait for their answers", guidance)
        self.assertIn("before drafting or returning JSON", guidance)
        self.assertIn("repeat this", guidance)

    def test_accepts_complete_result_for_short_readme(self):
        article = validate(valid_payload(), "- ide pertama\n- ide kedua\n")
        self.assertEqual(article["categories"], ["analisis"])
        self.assertIn("## Sumber", publisher.render_post(article, "2026-01-01"))

    def test_start_and_end_markers_group_readme_content_as_one_topic(self):
        readme = (
            "- catatan terpisah\n"
            "- ===START===\n"
            "Topik utama.\n"
            "1. Subbagian pertama\n"
            "- Rincian di dalam topik\n"
            "===END===\n"
            "- topik berikutnya\n"
        )
        topic = "Topik utama.\n1. Subbagian pertama\n- Rincian di dalam topik"
        payload = valid_payload()
        payload["source_items"] = [topic]

        article = validate(payload, readme)

        self.assertEqual(publisher.readme_items(readme), ["catatan terpisah", topic, "topik berikutnya"])
        self.assertEqual(
            publisher.remove_processed_items(readme, article["source_items"]),
            "- catatan terpisah\n- topik berikutnya\n",
        )

    def test_corrects_legacy_source_items_for_a_complete_marked_topic(self):
        readme = (
            "- catatan terpisah\n"
            "- ===START===\n"
            "Topik utama.\n"
            "1. Subbagian pertama\n"
            "- Rincian di dalam topik\n"
            "===END===\n"
        )
        topic = "Topik utama.\n1. Subbagian pertama\n- Rincian di dalam topik"
        payload = valid_payload()
        payload["source_items"] = [
            "catatan terpisah",
            "=START=",
            "Subbagian pertama",
            "Rincian di dalam topik",
        ]

        article = validate(payload, readme)

        self.assertEqual(article["source_items"], ["catatan terpisah", topic])

    def test_does_not_expand_a_partial_legacy_selection_to_a_full_topic(self):
        readme = (
            "- ===START===\n"
            "Topik utama.\n"
            "1. Subbagian pertama\n"
            "- Rincian di dalam topik\n"
            "===END===\n"
        )
        payload = valid_payload()
        payload["source_items"] = ["Subbagian pertama"]

        with self.assertRaisesRegex(publisher.ValidationError, "source unit"):
            validate(payload, readme)

    def test_rejects_short_article(self):
        payload = valid_payload()
        payload["content"] = "Ringkas.\n\n## Satu\n\nIsi.\n\n## Dua\n\nIsi."
        payload["source_items"] = ["item to process"]
        with self.assertRaisesRegex(publisher.ValidationError, "must contain"):
            validate(payload, "long " * 200 + "\n- item to process")

    def test_rejects_unsafe_category(self):
        payload = valid_payload()
        payload["categories"] = ["../_config"]
        payload["source_items"] = ["item to process"]
        with self.assertRaisesRegex(publisher.ValidationError, "lowercase letters"):
            validate(payload, "long " * 200 + "\n- item to process")

    def test_runner_does_not_enforce_prompt_research_for_short_readme(self):
        payload = valid_payload()
        payload["sources"] = []
        payload["source_items"] = ["raw notes"]
        article = validate(payload, "- raw notes")
        self.assertEqual(article["sources"], [])

    def test_requires_citations_for_every_source(self):
        payload = valid_payload()
        payload["content"] = payload["content"].replace("[2]", "second")
        payload["source_items"] = ["raw notes"]
        with self.assertRaisesRegex(publisher.ValidationError, "Cite every source"):
            validate(payload, "- raw notes")

    def test_requires_user_decision_for_exact_readme_duplicates(self):
        payload = valid_payload()
        payload["source_items"] = ["same note"]
        with self.assertRaisesRegex(publisher.ValidationError, "Resolve every exact duplicate"):
            validate(payload, "- same note\n- same note\n")

    def test_process_decision_removes_all_exact_duplicates_but_keeps_other_items(self):
        payload = valid_payload()
        payload["source_items"] = ["same note"]
        payload["duplicate_decisions"] = [{"item": "same note", "resolution": "process"}]
        article = validate(payload, "- same note\n- same note\n- keep this\n")
        self.assertIn("same note", article["source_items"])
        self.assertEqual(
            publisher.remove_processed_items("- same note\n- same note\n- keep this\n", article["source_items"]),
            "- keep this\n",
        )

    def test_skip_decision_leaves_duplicate_readme_data(self):
        payload = valid_payload()
        payload["source_items"] = ["keep this"]
        payload["duplicate_decisions"] = [{"item": "same note", "resolution": "skip"}]
        readme = "- same note\n- same note\n- keep this\n"
        article = validate(payload, readme)
        self.assertEqual(
            publisher.remove_processed_items(readme, article["source_items"]),
            "- same note\n- same note\n",
        )

    def test_detects_exact_data_in_published_post(self):
        payload = valid_payload()
        payload["source_items"] = ["old note"]
        payload["duplicate_decisions"] = [{"item": "old note", "resolution": "process"}]
        old_post = "---\nsource_items:\n  - \"old note\"\n---\nEarlier post."
        article = validate(payload, "- old note\n", {"old-post.md": old_post})
        self.assertEqual(article["source_items"], ["old note"])

    def test_does_not_treat_partial_text_match_as_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            posts_path = Path(directory)
            (posts_path / "old-post.md").write_text("The old note was discussed.", encoding="utf-8")
            self.assertEqual(publisher.find_duplicate_items("- old note\n", posts_path), [])

    def test_publish_cleans_only_processed_readme_items(self):
        payload = valid_payload()
        payload["source_items"] = ["publish this"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            readme_path = root / "README.md"
            posts_path = root / "_posts"
            posts_path.mkdir()
            readme_path.write_text("- publish this\n- keep pending\n", encoding="utf-8")
            output_path = root / "github-output"
            body = f"### Hasil AI (JSON)\n{json.dumps(payload, ensure_ascii=False)}"
            with (
                patch.object(publisher, "ROOT", root),
                patch.object(publisher, "README_PATH", readme_path),
                patch.object(publisher, "POSTS_PATH", posts_path),
                patch.dict(os.environ, {"ISSUE_BODY": body, "GITHUB_OUTPUT": str(output_path)}),
            ):
                publisher.main()

            self.assertEqual(readme_path.read_text(encoding="utf-8"), "- keep pending\n")
            posts = list(posts_path.glob("*.md"))
            self.assertEqual(len(posts), 1)
            self.assertIn('  - "publish this"', posts[0].read_text(encoding="utf-8"))
            self.assertIn("post_path=_posts/", output_path.read_text(encoding="utf-8"))

    def test_rejects_duplicate_json_keys(self):
        with self.assertRaisesRegex(publisher.ValidationError, "Duplicate JSON key"):
            publisher.issue_result("### Hasil AI (JSON)\n{\"title\":\"first\",\"title\":\"second\"}")

    def test_accepts_json_from_issue_comment(self):
        payload = valid_payload()
        result = publisher.issue_result(json.dumps(payload, ensure_ascii=False))
        self.assertEqual(result["title"], payload["title"])

    def test_auto_escapes_unescaped_quotes_inside_json_strings(self):
        payload = valid_payload()
        payload["content"] = payload["content"].replace(
            "Pembuka artikel",
            'Pembuka "artikel"',
        )
        payload["source_items"] = ['Orang yang Memiliki "Bukti" pada Bidang Tertentu']
        malformed = json.dumps(payload, ensure_ascii=False)
        malformed = malformed.replace(r'\"artikel\"', '"artikel"')
        malformed = malformed.replace(r'\"Bukti\"', '"Bukti"')

        result = publisher.issue_result(malformed)
        article = validate(
            result,
            '- Orang yang Memiliki "Bukti" pada Bidang Tertentu\n',
        )

        self.assertEqual(article["content"], payload["content"].strip())
        self.assertEqual(article["source_items"], payload["source_items"])

    def test_auto_repair_handles_quotes_followed_by_commas_inside_strings(self):
        payload = valid_payload()
        payload["content"] = payload["content"].replace(
            "Pembuka artikel",
            'Pembuka "waktu", "kesehatan", lalu lanjutkan.',
        )
        payload["source_items"] = ['Contoh "waktu", "kesehatan"']
        malformed = json.dumps(payload, ensure_ascii=False)
        malformed = malformed.replace(r'\"waktu\"', '"waktu"')
        malformed = malformed.replace(r'\"kesehatan\"', '"kesehatan"')

        result = publisher.issue_result(malformed)
        article = validate(
            result,
            '- Contoh "waktu", "kesehatan"\n',
        )

        self.assertEqual(
            article["content"],
            payload["content"].strip(),
        )
        self.assertEqual(article["source_items"], payload["source_items"])

    def test_auto_correction_does_not_accept_unrelated_json_errors(self):
        with self.assertRaisesRegex(
            publisher.ValidationError,
            "JSON|fields",
        ):
            publisher.issue_result('{"title":"missing comma" "description":"still malformed"}')


if __name__ == "__main__":
    unittest.main()
