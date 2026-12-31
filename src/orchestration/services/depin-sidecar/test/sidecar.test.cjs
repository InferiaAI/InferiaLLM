const { after, before, test } = require('node:test');
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { WebSocket } = require('ws');

// No gateway polling, wallet or cloud calls. Exercise the actual HTTP/WS server
// with no active accounts on a temporary loopback listener.
process.env.INTERNAL_API_KEY = 'test-only-internal-key';
const { server } = require('../dist/server.js');
const headers = { 'x-internal-api-key': process.env.INTERNAL_API_KEY };
let origin;

before(async () => {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    origin = 'http://127.0.0.1:' + server.address().port;
});

after(() => new Promise(resolve => server.close(resolve)));

test('health reports disabled providers until configured', async () => {
    const response = await fetch(origin + '/health');
    const { modules } = await response.json();
    assert.equal(modules.akash, 'disabled');
    assert.equal(modules.nosana, 'disabled');
});

test('retired provisioning rejects requests before reading the payload', async () => {
    const endpoint = origin + '/akash/deployments/create';
    assert.equal((await fetch(endpoint, { method: 'POST' })).status, 401);
    const response = await fetch(endpoint, {
        method: 'POST', headers: { ...headers, 'content-type': 'application/json' }, body: 'invalid json',
    });
    assert.equal(response.status, 410);
    assert.match((await response.json()).error, /unavailable/);
});

test('retired log subscriptions return an explicit error', async () => {
    const ws = new WebSocket(origin.replace('http:', 'ws:'));
    try {
        await once(ws, 'open');
        const result = once(ws, 'message');
        ws.send(JSON.stringify({ type: 'subscribe_logs', provider: 'akash', jobId: 'unused' }));
        const [message] = await result;
        assert.equal(JSON.parse(message.toString()).type, 'error');
    } finally {
        ws.close();
    }
});

test('a missing named credential cannot start a deployment', async () => {
    const response = await fetch(origin + '/nosana/jobs/launch', {
        method: 'POST', headers: { ...headers, 'content-type': 'application/json' },
        body: JSON.stringify({ credentialName: 'unconfigured' }),
    });
    assert.equal(response.status, 503);
});
