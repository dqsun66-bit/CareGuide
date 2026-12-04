const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'docs/agentarts/workflow-current-turn.js'), 'utf8');
const model = {
  model_id: 'existing-paid-model', model_deployment_id: 'existing-paid-model',
  model_name: 'configured-model', model_type: 'LLM', auth_id: 'credential-reference',
};

async function configure() {
  let saved;
  const context = vm.createContext({
    structuredClone,
    document: { cookie: '' },
    fetch: async (_url, options) => {
      if (options.method === 'PUT') {
        saved = JSON.parse(options.body);
        return { ok: true, status: 200 };
      }
      return { ok: true, json: async () => ({ workflow_details: {
        nodes: [{ id: 'node_start', type: 'Start' }, { id: 'node_llm', type: 'LLM', configs: { model } },
          { id: 'http', type: 'Http', configs: {} }], configs: {},
      } }) };
    },
  });
  vm.runInContext(source, context);
  await context.configureCurrentTurnWorkflow('synthetic-gateway-key');
  return saved.workflow_details;
}

test('request preparation preserves multiline model JSON, quotes, and backslashes', async () => {
  const details = await configure();
  const code = details.nodes.find(node => node.id === 'node_prepare').configs.code;
  const payload = { query: '这家医院“停车”\n路径 C:\\地图', user_id: 'user', conversation_id: 'chat',
    state: 'signed-state', decision: '{\n  "kind": "parking"\n}' };
  const python = process.env.CAREGUIDE_TEST_PYTHON || path.join(root, '.venv', 'Scripts', 'python.exe');
  const run = spawnSync(python, ['-c', code + '\nimport json,sys\nprint(json.dumps(main(json.loads(sys.stdin.read())),ensure_ascii=False))'],
    { input: JSON.stringify(payload), encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
  assert.equal(run.status, 0, run.stderr);
  const prepared = JSON.parse(run.stdout);
  assert.deepEqual(prepared, payload);
  // AgentArts JSON mode serializes substituted string values itself.
  const wire = JSON.parse(JSON.stringify(prepared));
  assert.deepEqual(JSON.parse(wire.decision), { kind: 'parking' });
});

test('reapplying workflow setup preserves the configured publishable model', async () => {
  const details = await configure();
  assert.deepEqual(details.nodes.find(node => node.id === 'node_llm').configs.model, model);
  assert.equal(details.configs.default_model.id, model.model_id);
  assert.equal(details.configs.default_model.auth_id, model.auth_id);
});
