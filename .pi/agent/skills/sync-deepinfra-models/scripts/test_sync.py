#!/usr/bin/env python3
import importlib.util, json, unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name('sync.py')
SPEC = importlib.util.spec_from_file_location('deepinfra_sync', MODULE_PATH)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


class SyncTests(unittest.TestCase):
    def test_discount_and_cache_pricing(self):
        model = {
            'pricing': {
                'type': 'tokens', 'cents_per_input_token': 0.00002,
                'cents_per_output_token': 0.00006, 'discount': 0.51,
                'rate_per_input_token_cached': 0.03,
            }
        }
        price = sync.prices(model)
        self.assertAlmostEqual(price['input'], 0.098)
        self.assertAlmostEqual(price['output'], 0.294)
        self.assertAlmostEqual(price['cacheRead'], 0.00294)
        self.assertTrue(price['_has_cache'])

    def test_zero_discount_and_no_cache(self):
        model = {'pricing': {'type': 'tokens', 'cents_per_input_token': 0.00001, 'cents_per_output_token': 0.00002}}
        price = sync.prices(model)
        self.assertEqual((price['input'], price['output'], price['cacheRead']), (0.1, 0.2, 0))
        self.assertFalse(price['_has_cache'])

    def test_provider_rsc_parser(self):
        source = sync.CACHE / 'aa-deepinfra.html'
        if not source.exists(): self.skipTest('no cached public provider source')
        rows = sync.parse_provider_records(sync.next_flight_text(source.read_text()))
        self.assertGreaterEqual(len(rows), 20)
        self.assertIn('moonshotai/Kimi-K3.1-Pro', {r['hostApiId'] for r in rows})

    def test_benchmark_alias_parser(self):
        frontier = sync.CACHE / 'aa-frontiercode.html'
        terminal = sync.CACHE / 'aa-terminalbench.html'
        if not frontier.exists() or not terminal.exists():
            self.skipTest('no cached public benchmark sources')
        rows = sync.parse_benchmark_records(
            sync.next_flight_text(frontier.read_text()),
            sync.next_flight_text(terminal.read_text()),
        )
        self.assertIn('tencent-hy4', rows)
        row = rows['tencent-hy4'][0]
        self.assertAlmostEqual(row['frontierCode20'], 0.312183838383838)
        self.assertAlmostEqual(row['terminalBench41'], 0.378787878787879)

    def test_benchmark_join_requires_both_pages(self):
        rows = sync.parse_benchmark_records('{"id":"a","slug":"m","score":0.5}')
        self.assertEqual(rows, {})


    def test_jsonc_replacement_preserves_comments_and_other_provider(self):
        text = '''{
  "providers": {
    "local": {
      // Keep this comment.
      "baseUrl": "http://localhost/v1",
      "models": [{"id": "local-model"}]
    },
    "deepinfra": {
      // Preserve provider cache options.
      "promptCacheKeyMode": "enabled",
      "models": [
        {"id": "old-model"}
      ]
    }
  }
}
'''
        result = sync.replace_deepinfra_models(text, [{'id': 'new-model'}])
        parsed = sync.validate_jsonc(result)
        self.assertEqual(parsed['providers']['local']['models'][0]['id'], 'local-model')
        self.assertEqual(parsed['providers']['deepinfra']['models'][0]['id'], 'new-model')
        self.assertIn('// Keep this comment.', result)
        self.assertIn('// Preserve provider cache options.', result)
        self.assertEqual(parsed['providers']['deepinfra']['promptCacheKeyMode'], 'enabled')

    def test_settings_scopes_default_and_compaction(self):
        cfg = {
            'defaultProvider': 'deepinfra', 'defaultModel': 'old-model',
            'enabledModels': ['deepinfra/old-model', 'llama.cpp/local'],
            'compaction': {'modelOverrides': {
                'deepinfra/zai-org/GLM-5.2': {'reserveTokens': 500000},
                'deepinfra/old-model': {'reserveTokens': 42},
            }},
        }
        selected = [{'id': 'new-model', 'adjusted': 30}, {'id': 'zai-org/GLM-5.2', 'adjusted': float('-inf')}]
        sync.apply_settings(cfg, selected, {'id': 'new-model'})
        self.assertEqual(cfg['defaultModel'], 'new-model')
        self.assertEqual(cfg['enabledModels'], ['deepinfra/new-model', 'deepinfra/zai-org/GLM-5.2', 'llama.cpp/local'])
        self.assertEqual(cfg['compaction']['modelOverrides'], {'deepinfra/zai-org/GLM-5.2': {'reserveTokens': 500000}})

    def test_balanced_pins_include_both_lists(self):
        def row(mid, score): return {'id': mid, 'adjusted': score}
        capability = [row('a', 50), row('b', 40), row('c', 30), row('d', 20)]
        value = [row('e', 10), row('c', 30), row('f', 9)]
        # The fourth capability-only model is outside the per-list allowance.
        self.assertEqual([r['id'] for r in sync.balanced_pins(capability, value)], ['a', 'b', 'c', 'e', 'f'])

    def test_openwebui_order_preserves_other_models(self):
        result = sync.merge_model_order(['existing/one', 'deepinfra/old', 'existing/two'], ['deepinfra/new'], 'deepinfra/new')
        self.assertEqual(result, ['deepinfra/new', 'existing/one', 'deepinfra/old', 'existing/two'])

    def test_model_entry_does_not_emit_cache_without_provider_rate(self):
        entry = sync.model_entry({
            'id': 'test/Model', 'model': {'max_tokens': 131072, 'tags': ['tools'],
                'pricing': {'type': 'tokens', 'cents_per_input_token': 0.00001, 'cents_per_output_token': 0.00002}},
            'price': {'input': .1, 'output': .2, 'cacheRead': 0, 'cacheWrite': 0, '_has_cache': False},
        }, {'max_output_tokens': 131072, 'prompt_cache_short_seconds': 300})
        self.assertNotIn('promptCache', entry)
        self.assertEqual(entry['cost']['cacheRead'], 0)

    def test_top_n_defaults_to_ten(self):
        policy = json.loads((sync.SKILL / 'policy.json').read_text())
        self.assertEqual(policy['top_n'], 10)

    def test_select_returns_top_ten_per_list(self):
        ranked = [{'id': f'm{i:02}', 'raw': 50.0 - i, 'adjusted': 50.0 - i, 'value': 100.0 - i,
                   'cost_task': 0.5} for i in range(15)]
        capability, values, selected = sync.select(ranked, 10, 10.0)
        self.assertEqual(len(capability), 10)
        self.assertEqual(len(values), 10)
        self.assertEqual(len(selected), 10)
        self.assertEqual(capability[0]['id'], 'm00')

    def test_plan_pi_writes_nothing_and_commit_applies(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            models_path = Path(tmp) / 'models.json'
            settings_path = Path(tmp) / 'settings.json'
            models_path.write_text(
                '{\n  "providers": {\n    "deepinfra": {\n      "models": [\n        {"id": "old-model"}\n      ]\n    }\n  }\n}\n')
            settings_path.write_text(json.dumps({
                'defaultProvider': 'deepinfra', 'defaultModel': 'old-model',
                'enabledModels': ['deepinfra/old-model'],
            }, indent=2) + '\n')
            policy = json.loads((sync.SKILL / 'policy.json').read_text())
            selected = [{'id': 'new/Model', 'adjusted': 30.0, 'model': {'max_tokens': 131072, 'tags': ['tools'],
                'pricing': {'type': 'tokens', 'cents_per_input_token': 0.00001, 'cents_per_output_token': 0.00002}},
                'price': {'input': .1, 'output': .2, 'cacheRead': 0, 'cacheWrite': 0, '_has_cache': False}}]
            plan = sync.plan_pi(selected, {'id': 'new/Model'}, models_path, settings_path, policy)
            # Planning must not touch disk.
            self.assertEqual(sync.validate_jsonc(models_path.read_text())['providers']['deepinfra']['models'][0]['id'], 'old-model')
            self.assertIn('new/Model', plan['models_added'])
            self.assertGreater(sync.change_count(plan), 0)
            sync.commit_pi(plan, selected, {'id': 'new/Model'})
            self.assertEqual(sync.validate_jsonc(models_path.read_text())['providers']['deepinfra']['models'][0]['id'], 'new/Model')
            self.assertEqual(json.loads(settings_path.read_text())['defaultModel'], 'new/Model')
            self.assertTrue(Path(str(models_path) + '.bak').exists())

    def test_change_count_is_zero_when_nothing_pending(self):
        plan = {'models_added': [], 'models_removed': [], 'models_changed': [], 'settings': {'changed': False}}
        self.assertEqual(sync.change_count(plan), 0)

    def _fixture(self, tmp):
        models_path = Path(tmp) / 'models.json'
        settings_path = Path(tmp) / 'settings.json'
        models_path.write_text(
            '{\n  "providers": {\n    "deepinfra": {\n      "models": [\n        {"id": "old-model"}\n      ]\n    }\n  }\n}\n')
        settings_path.write_text(json.dumps({
            'defaultProvider': 'deepinfra', 'defaultModel': 'old-model',
            'enabledModels': ['deepinfra/old-model'],
        }, indent=2) + '\n')
        selected = [{'id': 'new/Model', 'adjusted': 30.0, 'model': {'max_tokens': 131072, 'tags': ['tools'],
            'pricing': {'type': 'tokens', 'cents_per_input_token': 0.00001, 'cents_per_output_token': 0.00002}},
            'price': {'input': .1, 'output': .2, 'cacheRead': 0, 'cacheWrite': 0, '_has_cache': False}}]
        return models_path, settings_path, selected

    def test_plan_file_round_trips_without_reranking(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            models_path, settings_path, selected = self._fixture(tmp)
            policy = json.loads((sync.SKILL / 'policy.json').read_text())
            default = {'id': 'new/Model'}
            pi_plan = sync.plan_pi(selected, default, models_path, settings_path, policy)
            payload = sync.plan_payload(pi_plan, None, None, selected, default)
            plan_path = Path(tmp) / 'plan.json'
            sync.write_plan(plan_path, payload)
            # Writing a plan must not touch the live config.
            self.assertIn('old-model', sync.validate_jsonc(models_path.read_text())['providers']['deepinfra']['models'][0]['id'])
            loaded = sync.load_plan(plan_path)
            self.assertEqual(loaded['default'], 'new/Model')
            self.assertEqual(loaded['pi']['models_removed'], ['old-model'])
            sync.apply_plan(loaded, no_ntfy=True)
            self.assertEqual(sync.validate_jsonc(models_path.read_text())['providers']['deepinfra']['models'][0]['id'], 'new/Model')
            self.assertEqual(json.loads(settings_path.read_text())['defaultModel'], 'new/Model')

    def test_plan_file_is_not_world_readable(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            sync.write_plan(plan_path, {'schema': sync.PLAN_SCHEMA, 'pi': None, 'openwebui': None,
                                        'default': 'm', 'selected': []})
            self.assertEqual(plan_path.stat().st_mode & 0o077, 0)

    def test_plan_write_refuses_literal_credentials(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            leaky = {'schema': sync.PLAN_SCHEMA, 'selected': [], 'default': 'm', 'openwebui': None,
                     'pi': {'new_models_text': '{"apiKey": "abcdefghijklmnop1234"}'}}
            with self.assertRaises(SystemExit):
                sync.write_plan(plan_path, leaky)
            self.assertFalse(plan_path.exists())

    def test_plan_write_allows_env_var_references(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            ok = {'schema': sync.PLAN_SCHEMA, 'selected': [], 'default': 'm', 'openwebui': None,
                  'pi': {'new_models_text': '{"apiKey": "$LMSTUDIO_API_KEY"}'}}
            sync.write_plan(plan_path, ok)
            self.assertTrue(plan_path.exists())

    def test_load_plan_rejects_wrong_schema(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / 'plan.json'
            plan_path.write_text(json.dumps({'schema': 'something-else', 'default': 'm', 'selected': [],
                                             'pi': None, 'openwebui': None}))
            with self.assertRaises(SystemExit):
                sync.load_plan(plan_path)

    def _record(self, mid, ctx=1048576, inp=0.5625, outp=2.5, adjusted=30.0):
        return {
            'id': mid, 'adjusted': adjusted,
            'model': {'max_tokens': ctx, 'tags': ['tools']},
            'price': {'input': inp, 'output': outp, 'cacheRead': inp * 0.1,
                      'cacheWrite': 0, '_has_cache': True},
        }

    def test_openhands_plan_updates_extends_and_commits(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            profiles = Path(tmp) / 'profiles'
            profiles.mkdir()
            settings_path = Path(tmp) / 'settings.json'
            template = {
                'model': 'deepinfra/zai-org/GLM-5.3',
                'provider_connection_id': 'conn-1', 'auth_type': 'api_key',
                'max_input_tokens': None, 'max_output_tokens': None,
                'input_cost_per_token': 9e-07, 'output_cost_per_token': 4e-06,
                'reasoning_effort': 'high', 'extended_thinking_budget': 200000,
                'native_tool_calling': True, 'schema_version': 1,
            }
            (profiles / 'factory-glm53.json').write_text(json.dumps(template, indent=2) + '\n')
            settings_path.write_text(json.dumps({
                'active_profile': 'factory-glm53',
                'agent_settings': {'llm': {
                    'model': 'deepinfra/zai-org/GLM-5.3', 'api_key': 'ciphertext-secret-value',
                    'max_input_tokens': None, 'max_output_tokens': None,
                    'input_cost_per_token': 9e-07, 'output_cost_per_token': 4e-06,
                    'reasoning_effort': 'high', 'extended_thinking_budget': 200000,
                }},
            }, indent=2) + '\n')
            policy = json.loads((sync.SKILL / 'policy.json').read_text())
            selected = [self._record('zai-org/GLM-5.3'), self._record('tencent/Hy4', inp=0.834, outp=2.501)]
            snapshot = {
                'profiles': {'factory-glm53.json': template},
                'settings': {'exists': True, 'active_profile': 'factory-glm53', 'llm': {
                    'model': 'deepinfra/zai-org/GLM-5.3', 'max_input_tokens': None,
                    'max_output_tokens': None, 'input_cost_per_token': 9e-07,
                    'output_cost_per_token': 4e-06, 'reasoning_effort': 'high',
                    'extended_thinking_budget': 200000}},
            }
            plan = sync.plan_openhands_snapshot(selected, snapshot, policy, host=None,
                                                profiles_dir=str(profiles), settings_path=str(settings_path))
            # planning is side-effect free
            self.assertFalse((profiles / 'Hy4.json').exists())
            self.assertEqual(json.loads((profiles / 'factory-glm53.json').read_text())['max_output_tokens'], None)
            self.assertEqual(plan['profiles_added'], ['Hy4'])
            self.assertEqual(plan['profiles_updated'], ['factory-glm53'])
            self.assertTrue(plan['settings_changed'])
            self.assertTrue(plan['changed'])
            sync.apply_openhands_local(plan, profiles, settings_path)
            glm = json.loads((profiles / 'factory-glm53.json').read_text())
            hy4 = json.loads((profiles / 'Hy4.json').read_text())
            self.assertEqual(glm['max_input_tokens'], 1048576)
            self.assertEqual(glm['max_output_tokens'], 131072)
            self.assertAlmostEqual(glm['input_cost_per_token'], 5.625e-07)
            self.assertAlmostEqual(glm['output_cost_per_token'], 2.5e-06)
            self.assertIsNone(glm['reasoning_effort'])
            self.assertIsNone(glm['extended_thinking_budget'])
            self.assertEqual(hy4['model'], 'deepinfra/tencent/Hy4')
            self.assertEqual(hy4['provider_connection_id'], 'conn-1')
            self.assertAlmostEqual(hy4['input_cost_per_token'], 8.34e-07)
            self.assertTrue((profiles / 'factory-glm53.json.bak').exists())
            self.assertTrue(Path(str(settings_path) + '.bak').exists())
            doc = json.loads(settings_path.read_text())
            self.assertEqual(doc['agent_settings']['llm']['max_output_tokens'], 131072)
            self.assertEqual(doc['agent_settings']['llm']['api_key'], 'ciphertext-secret-value')
            self.assertIsNone(doc['agent_settings']['llm']['reasoning_effort'])

    def test_plan_file_round_trips_openhands(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            profiles = Path(tmp) / 'profiles'
            profiles.mkdir()
            (profiles / 'factory-glm53.json').write_text(json.dumps({
                'model': 'deepinfra/zai-org/GLM-5.3', 'provider_connection_id': 'conn-1',
                'max_input_tokens': None, 'max_output_tokens': None,
                'reasoning_effort': 'high', 'extended_thinking_budget': 200000,
            }, indent=2) + '\n')
            settings_path = Path(tmp) / 'settings.json'
            settings_path.write_text(json.dumps({
                'active_profile': 'factory-glm53',
                'agent_settings': {'llm': {'model': 'deepinfra/zai-org/GLM-5.3',
                    'max_input_tokens': None, 'max_output_tokens': None,
                    'input_cost_per_token': 9e-07, 'output_cost_per_token': 4e-06,
                    'reasoning_effort': 'high', 'extended_thinking_budget': 200000}},
            }, indent=2) + '\n')
            policy = json.loads((sync.SKILL / 'policy.json').read_text())
            selected = [self._record('zai-org/GLM-5.3')]
            snapshot = {
                'profiles': {'factory-glm53.json': {
                    'model': 'deepinfra/zai-org/GLM-5.3', 'provider_connection_id': 'conn-1',
                    'max_input_tokens': None, 'max_output_tokens': None,
                    'reasoning_effort': 'high', 'extended_thinking_budget': 200000}},
                'settings': {'exists': True, 'active_profile': 'factory-glm53', 'llm': {
                    'model': 'deepinfra/zai-org/GLM-5.3', 'max_input_tokens': None,
                    'max_output_tokens': None, 'input_cost_per_token': 9e-07,
                    'output_cost_per_token': 4e-06, 'reasoning_effort': 'high',
                    'extended_thinking_budget': 200000}},
            }
            oh_plan = sync.plan_openhands_snapshot(selected, snapshot, policy, host=None,
                                                   profiles_dir=str(profiles), settings_path=str(settings_path))
            payload = sync.plan_payload(None, None, oh_plan, selected, {'id': 'zai-org/GLM-5.3'})
            plan_path = Path(tmp) / 'plan.json'
            sync.write_plan(plan_path, payload)
            # plan writing leaves live config untouched
            self.assertIsNone(json.loads((profiles / 'factory-glm53.json').read_text())['max_output_tokens'])
            loaded = sync.load_plan(plan_path)
            self.assertEqual(loaded['openhands']['profiles_updated'], ['factory-glm53'])
            sync.apply_plan(loaded, no_ntfy=True)
            self.assertEqual(json.loads((profiles / 'factory-glm53.json').read_text())['max_output_tokens'], 131072)
            self.assertEqual(json.loads(settings_path.read_text())['agent_settings']['llm']['max_output_tokens'], 131072)

    def test_parse_targets(self):
        self.assertEqual(sync.parse_targets('all'), ['pi', 'openwebui', 'openhands'])
        self.assertEqual(sync.parse_targets('pi,openhands'), ['pi', 'openhands'])
        self.assertEqual(sync.parse_targets('1, 3'), ['pi', 'openhands'])
        self.assertEqual(sync.parse_targets('oh,webui'), ['openhands', 'openwebui'])
        with self.assertRaises(SystemExit):
            sync.parse_targets('bogus')

    def test_prompt_targets_default_and_choice(self):
        from unittest import mock
        with mock.patch('builtins.input', return_value=''):
            self.assertEqual(sync.prompt_targets(), ['pi', 'openwebui', 'openhands'])
        with mock.patch('builtins.input', return_value='pi,openhands'):
            self.assertEqual(sync.prompt_targets(), ['pi', 'openhands'])


if __name__ == '__main__':
    unittest.main()
