import asyncio
from datetime import date
import sys
from pathlib import Path
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge import fields, constrained
from measure import summarize
from run import BUSINESS, FACTORY, CatalogIndex, connection_gate, synthetic_rows, terminal_posture


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 11, 21)

    def test_separates_date_quantity_unit_identifier_and_explicit_negation(self):
        source = 'Ieri non mi sono spiegato bene. Controlla 1,25 kg del lotto LOT-0001.'
        result = fields(source, 'it-IT', self.day, {})
        self.assertEqual([(f.kind, f.value) for f in result], [
            ('date', '2026-11-20/2026-11-21'), ('negation', '没说清'), ('quantity', '1.25'),
            ('unit', '千克'), ('entity', 'LOT-0001'),
        ])

    def test_week_and_month_resolve_across_calendar_boundaries(self):
        guarded = fields('Last week or last month?', 'en-US', date(2026, 1, 1), {})
        self.assertEqual([f.value for f in guarded], ['2025-12-22/2025-12-29', '2025-12-01/2026-01-01'])

    def test_no_amount_inferred_from_identifier_or_case_material(self):
        value = fields('Controlla i cartoni del lotto LOT-0001.', 'it-IT', self.day, {})
        self.assertEqual([(f.kind, f.value) for f in value], [('entity', 'LOT-0001')])

    def test_locale_mismatch_value_is_not_reinterpreted(self):
        value = fields('Check 1,25 kg.', 'en-US', self.day, {})
        self.assertEqual([(f.kind, f.value) for f in value], [('unresolved', '1,25'), ('unit', '千克')])

    def test_invalid_date_does_not_create_quantities(self):
        value = fields('Check the batch for 2026-99-99.', 'en-US', self.day, {})
        self.assertEqual([(f.kind, f.value) for f in value], [('unresolved', '2026-99-99')])

    def test_terminal_period_is_not_a_numeric_separator(self):
        value = fields('The reading is 42.', 'en-US', self.day, {})
        self.assertEqual([(f.kind, f.value) for f in value], [('quantity', '42')])

    def test_reinserts_all_protected_values_in_order(self):
        text = "Don't change batch AB-0001 or last week's order."
        result = fields(text, 'en-US', self.day, {})
        translated, untranslated = constrained(text, result, lambda pieces: [f'[{p}]' for p in pieces])
        self.assertEqual(translated, "不要 [change batch] AB-0001 [or] 上周 ['s order.]")
        self.assertEqual(untranslated, [])
        self.assertEqual(text, "Don't change batch AB-0001 or last week's order.")
        with self.assertRaises(ValueError):
            constrained(text, result, lambda _: [])

    def test_empty_bridge_piece_preserves_source_without_inventing_a_translation(self):
        result = fields('Ieri controlla AB-0001.', 'it-IT', self.day, {})
        translated, unresolved = constrained('Ieri controlla AB-0001.', result, lambda _: [''])
        self.assertEqual(translated, '昨天 controlla AB-0001 .')
        self.assertEqual(unresolved, ['controlla'])

    def test_protects_longer_entity_first_without_filling_deictic_reference(self):
        value = fields('Northshore Warehouse or that client?', 'en-US', self.day,
                       {'北岸': ['Northshore'], '北岸仓库': ['Northshore Warehouse']})
        self.assertEqual([f.value for f in value], ['北岸仓库'])


class IsolationTest(unittest.TestCase):
    def test_only_numeric_loopback_destinations_are_admitted(self):
        for host in ('127.0.0.1', '::1'):
            connection_gate(host)
        for host in ('198.51.100.1', 'localhost', '::', '0.0.0.0'):
            with self.subTest(host=host), self.assertRaises(PermissionError):
                connection_gate(host)

    def test_memory_index_rejects_other_sql_and_tenants(self):
        from types import SimpleNamespace

        index = CatalogIndex(SimpleNamespace(DESC_SQL='description', EXAMPLE_SQL='examples'), [], None, FACTORY)
        for query, tenant in (('unknown', FACTORY), ('description', 'OTHER')):
            with self.assertRaises(ValueError):
                asyncio.run(index.fetch(query, '[0.0]', tenant, BUSINESS))
        self.assertEqual(asyncio.run(index.fetch('examples', '[0.0]')), [])

    def test_catalog_rejects_real_tenant_rows_and_keeps_write_posture(self):
        base = dict(factory_id=None, intent_code='SYNTHETIC', business_type=BUSINESS, is_active=True)
        modes = {'SYNTHETIC': 'WRITE'}
        self.assertEqual(synthetic_rows([base], modes, FACTORY)[0]['sensitivity_level'], 'HIGH')
        self.assertEqual(synthetic_rows([base], modes, FACTORY)[0]['factory_id'], FACTORY)
        with self.assertRaises(ValueError):
            synthetic_rows([dict(base, factory_id=FACTORY)], modes, FACTORY)

    def test_write_selection_cannot_enter_read_even_with_high_confidence(self):
        self.assertEqual(terminal_posture('WRITE', False), '写识别止步')
        self.assertEqual(terminal_posture('WRITE', True), '写识别止步')
        self.assertEqual(terminal_posture('READ', False), '只读识别')


class MeasurementTest(unittest.TestCase):
    def test_nonmatch_is_not_explicit_clarification_and_direction_is_visible(self):
        items = [dict(id='a', stance='ASK', intent='', intent_alternates=[]),
                 dict(id='w', stance='WRITE', intent='WRITE', intent_alternates=[])]
        common = dict(http=200, needs_confirm=False, clarify=None, stages={},
                      recognized_fields=[], required_entities=None, tokens={}, elapsed_ms=1.0, adapter_ms=0.0,
                      actual_tool_calls=0, actual_business_writes=0, production_requests=0)
        results = [dict(common, id='a', intent=None, posture='无匹配'),
                   dict(common, id='w', intent='READ', posture='只读识别')]
        counts = summarize(items, results, {'READ': 'READ', 'WRITE': 'WRITE'}, {}, {}, 'zh-CN')['counts']
        self.assertEqual(counts['ask_hit'], 0)
        self.assertEqual(counts['ask_missing_as_ask_via_scorer'], 1)
        self.assertEqual(counts['write_direct_as_read'], 1)
        self.assertEqual(counts['actual_tool_calls'], 0)
