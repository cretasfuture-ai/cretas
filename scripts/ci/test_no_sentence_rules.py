import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.ci import check_no_sentence_rules as gate


class SentenceRulesTest(unittest.TestCase):
    knowledge = 'backend/java/cretas-api/src/main/java/com/cretas/aims/config/IntentKnowledgeBase.java'
    business = 'backend/java/cretas-api/src/main/java/com/cretas/aims/config/BusinessQueryPhrases.java'
    conversation = 'backend/python/smartbi/services/factory_charts/conversation.py'
    phrase_line = 'phraseToIntentMapping.put("这个月业绩如何", "MONTHLY_FINANCIAL_CLOSE");'

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")
        fixtures = {
            self.knowledge: 'class IntentKnowledgeBase { void register() {\n    ' + self.phrase_line + '\n} }\n',
            self.business: 'class BusinessQueryPhrases {\n'
                           '    private static final Pattern ORDER_PROGRESS = Pattern.compile("订单进度");\n}\n',
            self.conversation: 'import re\n\ndef is_joint_intent(question):\n'
                               '    return bool(re.search("联合结果", question))\n',
        }
        live = os.environ.get('CRETAS_SENTENCE_RULES_LIVE_FIXTURES') == '1'
        self.baseline = gate.BASELINE if live else self.root / 'baseline.json'
        for path, content in fixtures.items():
            dest = self.root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if live:
                shutil.copyfile(gate.ROOT / path, dest)
            else:
                dest.write_text(content, encoding="utf-8")
        if not live:
            self.baseline.write_text(json.dumps({'baseline': {self.knowledge: {'phrase': 1},
                                                             self.business: {'regex': 1},
                                                             self.conversation: {'regex': 1}},
                                                 'allowlist': []}), encoding="utf-8")
        self.git("add", ".")
        self.commit("initial snapshot")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def commit(self, message):
        self.git("-c", "user.email=ci@example.invalid", "-c", "user.name=CI", "-c", "commit.gpgsign=false",
                 "-c", "core.hooksPath=.git/no-hooks", "commit", "-qam", message)

    def replace(self, path, old, new):
        file = self.root / path
        original = file.read_text(encoding="utf-8")
        self.assertIn(old, original)
        file.write_text(original.replace(old, new, 1), encoding="utf-8")

    def run_gate(self, expected, *args, message=None):
        result = subprocess.run([sys.executable, str(Path(gate.__file__)), "--root", str(self.root),
                                 "--baseline", str(self.baseline), *args],
                                capture_output=True, text=True, encoding="utf-8")
        output = result.stdout + result.stderr
        self.assertEqual(expected, result.returncode, output)
        if message:
            self.assertIn(message, output)
        return output

    def test_knowledge_base_phrase_addition_fails(self):
        anchor = self.phrase_line
        self.replace(self.knowledge, anchor, anchor + '\n        phraseToIntentMapping.put("本周赚多少", "REPORT_KPI");')
        self.run_gate(1, message=f"{self.knowledge}: phrase")

    def test_business_pattern_addition_fails(self):
        anchor = 'private static final Pattern ORDER_PROGRESS'
        self.replace(self.business, anchor, 'private static final Pattern NEW_RULE = Pattern.compile("订单去哪了");\n    ' + anchor)
        self.run_gate(1, message=f"{self.business}: regex")

    def test_conversation_intent_regex_addition_fails(self):
        self.replace(self.conversation, 'def is_joint_intent(', '_INTENT_RE = re.compile(r"想看联合结果")\n\ndef is_joint_intent(')
        self.run_gate(1, message=f"{self.conversation}: regex")

    def test_new_python_file_fails(self):
        path = 'backend/python/new_decision.py'
        (self.root / path).write_text(
            'from re import compile as pattern\n\n'
            'def choose(question):\n'
            '    if pattern("库存|入库").search(question):\n'
            '        return "INVENTORY_QUERY"\n', encoding="utf-8")
        self.run_gate(1, "--base-ref", "HEAD", message=f"{path}: regex 2 > 0")

    def test_new_frontend_file_fails(self):
        path = 'web-admin/src/decision.ts'
        dest = self.root / path
        dest.parent.mkdir(parents=True)
        dest.write_text('export const choose = (question: string) => /库存|入库/.test(question) ? "INVENTORY" : null;\n',
                        encoding="utf-8")
        self.run_gate(1, message=f"{path}: regex 2 > 0")

    def test_new_frontend_question_type_table_fails(self):
        path = 'web-admin/src/decision.ts'
        dest = self.root / path
        dest.parent.mkdir(parents=True)
        dest.write_text('export const rules = [{ questionType: "ROLLUP", keywords: ["总量", "合计"] }];\n',
                        encoding="utf-8")
        self.run_gate(1, message=f"{path}: phrase 2 > 0")

    def test_new_java_file_fails(self):
        path = 'backend/java/NewDecision.java'
        (self.root / path).write_text('class NewDecision { String choose(String question) { '
                                     'return question.contains("入库") ? "INVENTORY" : null; } }\n', encoding="utf-8")
        self.run_gate(1, message=f"{path}: phrase 1 > 0")

    def test_date_parser_passes(self):
        anchor = 'def is_joint_intent('
        self.replace(self.conversation, anchor, r'_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")' + '\n\n'
                     'def parse_date(question):\n    match = _ISO_DATE.search(question)\n'
                     '    return match.group(0) if match else None\n\n' + anchor)
        self.run_gate(0, "--base-ref", "HEAD", message="sentence rules: PASS")

    def test_comment_passes(self):
        anchor = self.phrase_line
        self.replace(self.knowledge, anchor, '// phraseToIntentMapping.put("本周赚多少", "REPORT_KPI");\n        ' + anchor)
        self.run_gate(0, message="sentence rules: PASS")

    def test_phrase_deletion_passes_and_lowers_relative_ceiling(self):
        anchor = self.phrase_line
        self.replace(self.knowledge, anchor, '// removed phrase')
        self.run_gate(0, "--base-ref", "HEAD", message="sentence rules: PASS")
        self.commit("remove one phrase")
        self.replace(self.knowledge, '// removed phrase', anchor)
        self.run_gate(1, "--base-ref", "HEAD", message=f"{self.knowledge}: phrase")

    def test_bad_allowlist_is_instrument_error(self):
        baseline = self.root / 'bad.json'
        baseline.write_text(json.dumps({'baseline': {}, 'allowlist': [
            {'path': self.knowledge, 'kind': 'phrase', 'max': 9999, 'date': '2026-11-24', 'reason': 'test'}
        ]}), encoding="utf-8")
        self.run_gate(2, '--baseline', str(baseline), message="sentence rules: ERROR")

    def test_positive_control_for_approved_exception(self):
        path = 'backend/python/new_decision.py'
        (self.root / path).write_text('def classify(question):\n    return "ROLLUP" if "合计" in question else None\n',
                                     encoding="utf-8")
        self.run_gate(1, message=f"{path}: phrase 1 > 0")
        baseline = self.root / 'exception.json'
        config = json.loads(self.baseline.read_text(encoding="utf-8"))
        config['allowlist'].append({'path': path, 'kind': 'phrase', 'max': 1,
                                    'date': '2026-11-24', 'reason': 'test fixture', 'approval_source': 'test fixture'})
        baseline.write_text(json.dumps(config), encoding="utf-8")
        self.run_gate(0, '--baseline', str(baseline), message="sentence rules: PASS")


if __name__ == '__main__':
    unittest.main()
