const { after, before, test } = require('node:test');
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { WebSocket } = require('ws');

// No gateway polling, wallet or cloud calls. Exercise the actual HTTP/WS server
// with no active accounts on a temporary loopback listener.
process.env.INTERNAL_API_KEY = 'test-only-internal-key';
const { server, fetchConfigFromGateway } = require('../dist/server.js');
const headers = { 'x-internal-api-key': process.env.INTERNAL_API_KEY };
let origin;

before(async () => {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    origin = 'http://127.0.0.1:' + server.address().port;
});

after(() => new Promise(resolve => server.close(resolve)));

test('health reports only Nosana and no credential names', async () => {
    const response = await fetch(origin + '/health');
    const { service, modules } = await response.json();
    assert.equal(response.headers.has('access-control-allow-origin'), false);
    assert.equal(service, 'inferia-nosana');
    assert.deepEqual(modules, { nosana: 'disabled' });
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

test('log subscriptions require internal authentication on the handshake', async () => {
    for (const supplied of [{}, { 'x-internal-key': 'invalid' }]) {
        const ws = new WebSocket(origin.replace('http:', 'ws:'), { headers: supplied });
        await assert.rejects(once(ws, 'open'), /401/);
    }
});

test('malformed requests do not echo job data', async () => {
    const response = await fetch(origin + '/nosana/jobs/launch', {
        method: 'POST', headers: { ...headers, 'content-type': 'application/json' },
        body: '{"secret":"private-job-data"',
    });
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'Invalid request body' });
});

test('retired log subscriptions return an explicit error', async () => {
    const ws = new WebSocket(origin.replace('http:', 'ws:'), { headers });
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

test('credential refresh retires old keys and never selects an ambiguous account', async t => {
    const { NosanaService } = require('../dist/modules/nosana/nosana_service.js');
    const localFetch = global.fetch;
    const balance = (name = '') => localFetch(origin + '/nosana/balance' + name, { headers });
    let keys = [{ name: 'one', key: 'first-test-key' }, { name: 'two', key: 'other-test-key' }];
    const gateway = t.mock.method(global, 'fetch', async () =>
        Response.json({ providers: { depin: { nosana: { api_keys: keys } } } }));
    t.mock.method(NosanaService.prototype, 'recoverJobs', async () => {});
    t.mock.method(NosanaService.prototype, 'getBalance', async () => ({ nos: 1 }));
    const retired = t.mock.method(NosanaService.prototype, 'retire');
    await fetchConfigFromGateway();
    const [url, options] = gateway.mock.calls[0].arguments;
    assert.match(url, /\/internal\/config\/credentials$/);
    assert.equal(options.headers.get('x-internal-api-key'), process.env.INTERNAL_API_KEY);
    assert.equal(options.redirect, 'error');
    assert.equal((await balance()).status, 503);
    assert.equal((await balance('?credentialName=one')).status, 200);

    keys = [{ name: 'one', key: 'rotated-test-key' }];
    t.mock.method(NosanaService.prototype, 'init', async () => { throw new Error('sensitive-error'); });
    const log = t.mock.method(console, 'error', () => {});
    await fetchConfigFromGateway();
    assert.equal(retired.mock.callCount(), 2);
    assert.equal((await balance('?credentialName=one')).status, 503);
    assert.equal((await balance()).status, 503);
    assert.doesNotMatch(JSON.stringify(log.mock.calls.map(c => c.arguments)), /sensitive-error|test-key/);
});

test('auth responses and errors stay out of service logs', async t => {
    const { NosanaService } = require('../dist/modules/nosana/nosana_service.js');
    const { internalRequest } = require('../dist/internal.js');
    const output = [];
    for (const level of ['log', 'warn', 'error']) {
        t.mock.method(console, level, (...args) => output.push(...args));
    }
    const request = t.mock.method(global, 'fetch', async () =>
        Response.json({ signature: 'sensitive-signature', userAddress: 'test-id' }));
    const account = new NosanaService({ apiKey: 'sensitive-api-key' });
    const { header } = await account.generateExternalSignatureAuth('example');
    assert.match(header, /sensitive-signature/);
    assert.equal(request.mock.calls[0].arguments[1].redirect, 'error');
    request.mock.mockImplementation(async () => new Response('sensitive-error', { status: 403 }));
    await assert.rejects(internalRequest('http://localhost/internal/test'), /^Error: Internal request failed \(403\)$/);
    assert.doesNotMatch(JSON.stringify(output), /sensitive-/);
});
