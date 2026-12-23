// Runs the JavaScript of one n8n Code node outside n8n, with the globals the
// workflows use mocked. Usage: node harness.js <spec.json>; prints the result.
// spec: { code, input: [json...], binary: "<base64>", env: {}, nodes: {name: json}, static: {} }
const fs = require('fs');
const spec = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const items = (spec.input || []).map((json) => ({ json }));
const store = spec.static || {};
const ctx = {
  helpers: {
    getBinaryDataBuffer: async (i, prop) => Buffer.from(spec.binary || '', 'base64'),
  },
};
const globals = {
  $input: { first: () => items[0], all: () => items },
  $env: spec.env || {},
  $getWorkflowStaticData: () => store,
  $: (name) => {
    const val = (spec.nodes || {})[name];
    const list = Array.isArray(val) ? val.map((json) => ({ json })) : [{ json: val }];
    return { first: () => list[0], all: () => list };
  },
  require,
};
const fn = new Function(...Object.keys(globals),
  `return (async function () {\n${spec.code}\n}).call(this);`);
fn.call(ctx, ...Object.values(globals))
  .then((out) => console.log(JSON.stringify({ ok: true, out, static: store })))
  .catch((e) => console.log(JSON.stringify({ ok: false, error: e.message, static: store })));
