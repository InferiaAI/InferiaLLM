const { test } = require('node:test');
const assert = require('node:assert/strict');
process.env.INTERNAL_API_KEY = 'test-only-internal-key';
const { NosanaService } = require('../dist/modules/nosana/nosana_service.js');

// Stub all outbound calls, including audit delivery. A second unexpected
// write fails the test even if the adapter subsequently masks its error.
function account(t) {
    const request = t.mock.method(global, 'fetch', async () => { throw new Error('Unexpected request'); });
    const service = new NosanaService({ apiKey: 'test-only' });
    const audit = t.mock.method(service, 'sendAuditLog', async () => {});
    service.watchedDeployments.set('deploy1', { deploymentId: 'deploy1', jobAddresses: ['job1'], userStopped: false });
    return { service, request, audit };
}

test('a pending stop stays pending until the deployment is stopped', async t => {
    const { service, request, audit } = account(t);
    for (const status of ['STOPPING', 'STOPPED']) {
        request.mock.mockImplementation(async url =>
            Response.json(url.endsWith('/jobs') ? { jobs: [] } : { status }));
        const stop = await service.stopJob('job1');
        assert.equal(stop.status, status.toLowerCase());
        assert.equal(stop.deploymentId, 'deploy1');
        assert.match(request.mock.calls.at(-1).arguments[0], /\/deployments\/deploy1\/stop$/);
        assert.equal(audit.mock.calls.at(-1).arguments[0].action,
            status === 'STOPPING' ? 'DEPLOYMENT_STOP_REQUESTED' : 'DEPLOYMENT_STOPPED');
        const job = await service.getJob('job1');
        assert.equal(job.jobState, status === 'STOPPING' ? 'STOPPING' : 3);
    }
});

test('failed or ambiguous stops preserve operator intent without a second write', async t => {
    const { service, request } = account(t);
    for (const response of [
        Response.json({ status: 'RUNNING' }), Response.json({ status: 'ERROR' }), Response.json({}),
        new Response('malformed'), new Response('', { status: 401 }), new Response('', { status: 429 }),
        new Response('', { status: 503 }), new Error('network timeout'),
    ]) {
        request.mock.resetCalls();
        request.mock.mockImplementation(async () => {
            if (response instanceof Error) throw response;
            return response;
        });
        await assert.rejects(service.stopJob('job1'), /Could not stop job/);
        assert.equal(request.mock.callCount(), 1);
        assert.equal(service.watchedDeployments.get('deploy1').userStopped, true);
    }
});

test('only a missing deployment permits job fallback, with matching stop evidence', async t => {
    const { service, request } = account(t);
    const receipt = { job: 'job1', delisted: false, tx: 'signature' };
    for (const [result, confirmed] of [
        [receipt, true],
        [{ ...receipt, outcome: 'ended' }, true],
        [{ ...receipt, delisted: true, outcome: 'delisted' }, true],
        [{ ...receipt, tx: null, outcome: 'already_terminal' }, true],
        [{ ...receipt, tx: null }, false],
        [{ ...receipt, job: 'other' }, false],
        [{ ...receipt, outcome: 'delisted' }, false],
        [{ status: 'STOPPING' }, false],
    ]) {
        request.mock.resetCalls();
        request.mock.mockImplementation(async url => url.endsWith('/deployments/deploy1/stop')
            ? new Response('', { status: 404 }) : Response.json(result));
        if (confirmed) assert.equal((await service.stopJob('job1')).status, 'stopped');
        else await assert.rejects(service.stopJob('job1'));
        assert.equal(request.mock.callCount(), 2);
        assert.match(request.mock.calls[1].arguments[0], /\/jobs\/job1\/stop$/);
    }
});

test('a wallet stop never resubmits an unconfirmed transaction', async t => {
    const { service } = account(t);
    service.authMode = 'wallet';
    const send = t.mock.fn(async () => { throw new Error('429'); });
    service.client = {
        jobs: { get: async () => ({ state: 1 }), end: async () => ({}) },
        solana: { buildSignAndSend: send },
    };
    await assert.rejects(service.stopJob('11111111111111111111111111111111'));
    assert.equal(send.mock.callCount(), 1);
});
