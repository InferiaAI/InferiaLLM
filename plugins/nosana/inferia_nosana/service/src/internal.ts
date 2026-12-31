import { timingSafeEqual } from 'node:crypto';
import type { IncomingMessage } from 'node:http';

const secret = process.env.INTERNAL_API_KEY?.trim() || '';
if (!secret) {
    throw new Error("Set INTERNAL_API_KEY before starting the optional compute sidecar");
}
const expected = Buffer.from(secret);

export function checkInternalKey(req: IncomingMessage): 200 | 401 | 403 {
    const key = req.headers['x-internal-api-key'] ?? req.headers['x-internal-key'];
    if (!key || typeof key !== 'string') return 401;
    const supplied = Buffer.from(key);
    return supplied.length === expected.length && timingSafeEqual(supplied, expected) ? 200 : 403;
}

// The internal key may only be sent to the configured gateway or controller.
// A redirect is never a valid response from either service.
export async function internalRequest(url: string, payload?: unknown): Promise<Response> {
    const headers = new Headers({ 'X-Internal-API-Key': secret });
    if (payload !== undefined) headers.set('Content-Type', 'application/json');
    const response = await fetch(url, {
        method: payload === undefined ? 'GET' : 'POST',
        body: JSON.stringify(payload),
        headers,
        redirect: 'error',
        signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) {
        await response.body?.cancel();
        throw new Error(`Internal request failed (${response.status})`);
    }
    if (payload !== undefined) await response.body?.cancel();
    return response;
}
