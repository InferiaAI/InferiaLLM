import express from 'express';
import http from 'http';
import { WebSocketServer, WebSocket } from 'ws';
import { checkInternalKey, internalRequest } from './internal';
import crypto from 'crypto';
import { NosanaService } from './modules/nosana/nosana_service';

const app = express();
export const server = http.createServer(app);
const wss = new WebSocketServer({
    server,
    maxPayload: 16 * 1024,
    verifyClient: ({ req }: { req: http.IncomingMessage }) => checkInternalKey(req) === 200,
});
// DEPIN_SIDECAR_PORT lets host-network deployments remap the sidecar off 3000;
// PORT kept as a fallback for backward compat. The control plane derives the
// sidecar URL from the SAME DEPIN_SIDECAR_PORT (see common/service_ports.py).
const PORT = Number(process.env.DEPIN_SIDECAR_PORT || process.env.PORT || 3000);
if (!Number.isInteger(PORT) || PORT < 1 || PORT > 65535) {
    throw new Error('Invalid DEPIN_SIDECAR_PORT');
}

const API_GATEWAY_URL = process.env.API_GATEWAY_URL || "http://localhost:8000";

app.disable('x-powered-by');
app.use((req, res, next) => {
    if (req.path === '/health') return next();
    const status = checkInternalKey(req);
    if (status !== 200) return res.status(status).json({ error: 'Internal authentication required' });
    next();
});

// Retired before credential handling. This path previously submitted a paid
// transaction without a working manifest delivery or shutdown implementation.
const retiredProvider = "Akash provisioning is unavailable. Contact the operator for an enabled compute provider.";
app.use('/akash', (_req, res) => {
    res.status(410).json({ error: retiredProvider });
});

// Multi-credential support: Map of credential name -> NosanaService
const nosanaServices: Map<string, NosanaService> = new Map();
let defaultCredential = 'default';

// Never substitute a different account for a missing named credential.
// Older single-account installs may omit the name.
function getNosanaService(credentialName?: string): NosanaService | null {
    return nosanaServices.get(credentialName ?? defaultCredential) ?? null;
}

// Helper to initialize/refresh a single Nosana service
const initNosanaService = async (
    name: string,
    privateKey: string | undefined,
    apiKey: string | undefined,
    rpc?: string
): Promise<NosanaService | null> => {
    if (!privateKey && !apiKey) {
        return null;
    }

    try {
        const service = new NosanaService({ privateKey, apiKey, rpcUrl: rpc });
        await service.init();
        await service.recoverJobs(name);
        return service;
    } catch {
        console.error('[Sidecar] Could not initialize the configured Nosana account');
        return null;
    }
};


// --- Polling Logic (Fetch from Gateway) ---
let fetchingConfig = false;

// Track credential fingerprints to detect changes (avoids unnecessary re-init)
const credentialFingerprints: Map<string, string> = new Map();

const computeFingerprint = (key?: string, apiKey?: string): string => {
    const raw = JSON.stringify([key, apiKey]);
    return crypto.createHash('sha256').update(raw).digest('hex');
};

export async function fetchConfigFromGateway() {
    if (fetchingConfig) return;
    fetchingConfig = true;
    try {
        const response = await internalRequest(`${API_GATEWAY_URL}/internal/config/credentials`);
        const data = await response.json();
        if (!data || !data.providers) throw new Error('Invalid configuration');

        const providers = data.providers;
        const depin = providers.depin || {};
        const nosanaConfig = depin.nosana || {};

        // --- Build the full credential map from config ---
        // This collects ALL credentials: legacy single key + api_keys list
        const desiredCredentials: Map<string, { privateKey?: string; apiKey?: string }> = new Map();

        // 1. Legacy single credential → "default"
        const legacyKey = nosanaConfig.wallet_private_key;
        const legacyApiKey = nosanaConfig.api_key;
        if (legacyKey || legacyApiKey) {
            desiredCredentials.set('default', {
                privateKey: legacyKey || undefined,
                apiKey: legacyApiKey || undefined,
            });
        }

        // 2. Named credentials from api_keys list
        const apiKeysList: Array<{ name: string; key: string; is_active?: boolean }> = nosanaConfig.api_keys || [];
        for (const entry of apiKeysList) {
            if (entry.is_active === false) continue; // Skip disabled credentials

            // Validate credential name
            if (typeof entry.name !== 'string' || !entry.name.trim() || typeof entry.key !== 'string' || !entry.key.trim()) {
                console.warn(`[Sidecar] Skipping Nosana credential with a missing name or key`);
                continue;
            }

            const credName = entry.name.trim();

            // Warn about reserved name collision
            if (credName === 'default') {
                if (desiredCredentials.has('default')) {
                    console.warn(`[Sidecar] Credential named 'default' conflicts with legacy config. Skipping api_keys entry.`);
                    continue;
                }
                console.warn(`[Sidecar] Using api_keys entry 'default' (no legacy config found).`);
            }

            // Skip duplicates within the api_keys list
            if (desiredCredentials.has(credName)) {
                console.warn(`[Sidecar] Duplicate credential name in api_keys. Keeping first occurrence.`);
                continue;
            }

            desiredCredentials.set(credName, {
                apiKey: entry.key,
            });
        }

        defaultCredential = desiredCredentials.size === 1
            ? desiredCredentials.keys().next().value! : 'default';
        // Stop selecting removed or rotated keys before trying replacements.
        // Failed initialization must never keep a stale credential active.
        for (const [name, service] of nosanaServices) {
            const next = desiredCredentials.get(name);
            if (next && credentialFingerprints.get(name) === computeFingerprint(next.privateKey, next.apiKey)) {
                continue;
            }
            service.retire();
            nosanaServices.delete(name);
            credentialFingerprints.delete(name);
        }
        for (const [name, cred] of desiredCredentials) {
            if (nosanaServices.has(name)) continue;
            const service = await initNosanaService(name, cred.privateKey, cred.apiKey, process.env.SOLANA_RPC_URL);
            if (service) {
                nosanaServices.set(name, service);
                credentialFingerprints.set(name, computeFingerprint(cred.privateKey, cred.apiKey));
            }
        }
    } catch {
        console.error('[Sidecar] Could not refresh credentials from the gateway. Retrying.');
    } finally {
        fetchingConfig = false;
    }
}

// --- NOSANA ROUTES ---
const nosanaRouter = express.Router();

// Job state helper matches Watchdog logic
const isJobTerminated = (state: any): boolean => {
    // 2=COMPLETED, 3=STOPPED, 4=QUIT/FAILED in some versions
    return state === 2 || state === 3 || state === 4 || state === 'COMPLETED' || state === 'STOPPED';
};

// Middleware to check initialization
nosanaRouter.use((req, res, next) => {
    const credName = req.body?.credentialName ?? req.query?.credentialName;
    if (credName !== undefined && (typeof credName !== 'string' || !credName.trim())) {
        return res.status(400).json({ error: 'Invalid credential name' });
    }
    const service = getNosanaService(credName);
    if (!service) {
        return res.status(503).json({
            error: "Nosana account unavailable"
        });
    }
    (req as any).nosanaService = service;
    next();
});

nosanaRouter.get('/balance', async (req, res) => {
    try {
        const service = (req as any).nosanaService as NosanaService;
        const balance = await service.getBalance();
        res.json(balance);
    } catch {
        res.status(500).json({ error: "Nosana request failed" });
    }
});

nosanaRouter.post('/jobs/launch', async (req, res) => {
    const { jobDefinition, marketAddress, resources_allocated, isConfidential = true, credentialName } = req.body ?? {};
    if (!jobDefinition || !marketAddress) return res.status(400).json({ error: "Missing definition/market" });

    try {
        const service = (req as any).nosanaService as NosanaService;
        const result = await service.launchJob(jobDefinition, marketAddress, isConfidential);

        // Watchdog
        service.watchJob(
            result.jobAddress,
            process.env.ORCHESTRATOR_URL || `http://localhost:${process.env.HTTP_PORT || "8080"}`,
            {
                jobDefinition,
                marketAddress,
                isConfidential,
                deploymentUuid: result.deploymentUuid,
                resources_allocated: resources_allocated || { gpu_allocated: 1, vcpu_allocated: 8, ram_gb_allocated: 32 },
                credentialName,
            }
        ).catch(() => console.error('[Sidecar] Job monitoring stopped unexpectedly'));

        res.json(result);
    } catch {
        res.status(500).json({ error: "Nosana request failed" });
    }
});

nosanaRouter.post('/jobs/stop', async (req, res) => {
    const { jobAddress } = req.body ?? {};
    if (typeof jobAddress !== "string" || !/^[A-Za-z0-9_-]+$/.test(jobAddress)) {
        return res.status(400).json({ error: "Invalid jobAddress" });
    }

    try {
        const service = (req as any).nosanaService as NosanaService;
        const result = await service.stopJob(jobAddress);
        res.json(result);
    } catch {
        res.status(500).json({ error: "Nosana request failed" });
    }
});

nosanaRouter.get('/jobs/:address', async (req, res) => {
    try {
        const service = (req as any).nosanaService as NosanaService;
        const result = await service.getJob(req.params.address);
        res.json(result);
    } catch {
        res.status(500).json({ error: "Nosana request failed" });
    }
});

nosanaRouter.get('/jobs/:address/logs', async (req, res) => {
    try {
        const service = (req as any).nosanaService as NosanaService;
        const result = await service.getJobLogs(req.params.address);
        res.json(result);
    } catch {
        res.status(500).json({ error: "Nosana request failed" });
    }
});

app.use('/nosana', express.json(), nosanaRouter);
// Never let Express echo malformed job payloads or stack traces.
const rejectBody: express.ErrorRequestHandler = (error, _req, res, _next) => {
    res.status(error.status === 413 ? 413 : 400).json({ error: 'Invalid request body' });
};
app.use(rejectBody);


// --- GLOBAL HEALTH ---
app.get('/health', (req, res) => {
    res.json({
        status: "ok",
        service: "inferia-nosana",
        modules: {
            nosana: nosanaServices.size ? "active" : "disabled"
        },
        config_source: "gateway-api"
    });
});

// --- WEBSOCKET LOG STREAMING ---
wss.on('connection', (ws: WebSocket) => {
    ws.on('error', () => console.warn('[WS] Log connection closed unexpectedly'));
    let streamer: any = null;

    ws.on('message', async (message: string) => {
        try {
            const data = JSON.parse(message);

            if (data.type === 'subscribe_logs') {
                const { provider, jobId, nodeAddress, credentialName } = data;

                // Validate credentialName is a string if provided
                if (credentialName !== undefined && typeof credentialName !== 'string') {
                    ws.send(JSON.stringify({
                        type: 'error',
                        message: 'Invalid credentialName: must be a string'
                    }));
                    return;
                }

                if (provider === 'nosana') {
                    const service = getNosanaService(credentialName);
                    if (!service) {
                        ws.send(JSON.stringify({
                            type: 'error',
                            message: 'Nosana account unavailable'
                        }));
                        return;
                    }

                    try {
                        // 1. Check job state first
                        const job = await service.getJob(jobId);

                        if (isJobTerminated(job.jobState)) {
                            console.log(`[WS] Job ${jobId} is finished (State: ${job.jobState}). Fetching IPFS logs...`);
                            ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Job has finished. Retrieving historical logs from IPFS..." }));

                            const logsData = await service.getJobLogs(jobId);
                            if (logsData.status === 'completed') {
                                const result = logsData.result;

                                // Helper to process and send logs
                                const sendLogs = (logs: any) => {
                                    if (Array.isArray(logs)) {
                                        logs.forEach(l => {
                                            const line = typeof l === 'string' ? l : (l.log || l.message);
                                            if (line) {
                                                ws.send(JSON.stringify({ type: 'log', data: line }));
                                            } else if (l.logs) {
                                                sendLogs(l.logs);
                                            }
                                        });
                                    }
                                };

                                if (result && typeof result === 'object') {
                                    const resAny = result as any;
                                    let foundLogs = false;

                                    if (resAny.opStates && Array.isArray(resAny.opStates)) {
                                        resAny.opStates.forEach((op: any) => {
                                            if (op.logs) {
                                                sendLogs(op.logs);
                                                foundLogs = true;
                                            }
                                        });
                                    } else if (resAny.logs) {
                                        sendLogs(resAny.logs);
                                        foundLogs = true;
                                    } else {
                                        sendLogs(result);
                                        foundLogs = true;
                                    }

                                    if (!foundLogs) {
                                        ws.send(JSON.stringify({ type: 'log', data: '[SYSTEM] No historical logs found.' }));
                                    }
                                }

                                ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] --- END OF HISTORICAL LOGS ---" }));
                            } else {
                                ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Historical logs are still being processed or not available." }));
                            }
                            return;
                        }

                        // 2. If running, use streamer
                        // Pass Nosana deployment ID for SDK auth header generation
                        const nosanaDeploymentId = (job as any).deploymentId || jobId;
                        // Get the actual job address (not deployment ID) for log streaming
                        const nosanaJobAddress = (job as any).jobAddress && (job as any).jobAddress.length >= 43
                            ? (job as any).jobAddress
                            : jobId;
                        streamer = await service.getLogStreamer(nosanaDeploymentId);

                        if (!streamer) {
                            // API mode - use polling-based log retrieval
                            console.log(`[WS] API mode detected - using polling for logs: ${jobId}`);
                            ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Using API-based log retrieval (polling)..." }));

                            // Start polling for logs
                            const pollInterval = setInterval(async () => {
                                try {
                                    if (ws.readyState !== WebSocket.OPEN) {
                                        clearInterval(pollInterval);
                                        return;
                                    }

                                    const jobStatus = await service.getJob(jobId);

                                    if (isJobTerminated(jobStatus.jobState)) {
                                        // Job finished - get final logs
                                        ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Job finished, fetching final results..." }));
                                        const logsData = await service.getJobLogs(jobId);
                                        if (logsData.status === 'completed') {
                                            const result = logsData.result;
                                            const sendLogs = (logs: any) => {
                                                if (Array.isArray(logs)) {
                                                    logs.forEach((l: any) => {
                                                        const line = typeof l === 'string' ? l : (l.log || l.message);
                                                        if (line) {
                                                            ws.send(JSON.stringify({ type: 'log', data: line }));
                                                        } else if (l.logs) {
                                                            sendLogs(l.logs);
                                                        }
                                                    });
                                                }
                                            };
                                            if (result && typeof result === 'object') {
                                                const resAny = result as any;
                                                if (resAny.opStates && Array.isArray(resAny.opStates)) {
                                                    resAny.opStates.forEach((op: any) => {
                                                        if (op.logs) sendLogs(op.logs);
                                                    });
                                                } else if (resAny.logs) {
                                                    sendLogs(resAny.logs);
                                                } else {
                                                    sendLogs(result);
                                                }
                                            }
                                        }
                                        ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] --- END OF LOGS ---" }));
                                        clearInterval(pollInterval);
                                        return;
                                    }

                                    // Job still running - just acknowledge
                                    ws.send(JSON.stringify({ type: 'log', data: `[SYSTEM] Job still running (state: ${jobStatus.jobState})...` }));

                                } catch (err: any) {
                                    console.error('[WS] Log polling failed');
                                    ws.send(JSON.stringify({ type: 'error', message: 'Log stream unavailable' }));
                                    clearInterval(pollInterval);
                                }
                            }, 10000); // Poll every 10 seconds

                            // Store interval for cleanup
                            (ws as any).pollInterval = pollInterval;
                            return;
                        }

                        streamer.on('log', (log: any) => {
                            if (ws.readyState === WebSocket.OPEN) {
                                ws.send(JSON.stringify({ type: 'log', data: log }));
                            }
                        });

                        streamer.on('error', (err: Error) => {
                            if (ws.readyState === WebSocket.OPEN) {
                                ws.send(JSON.stringify({ type: 'error', message: 'Log stream unavailable' }));
                            }
                        });

                        // Get the actual job address for log streaming (not deployment ID)
                        // Job addresses are ~43 chars (Solana pubkey), deployment IDs are ~38 chars
                        // We need to fetch the actual job address from the deployment
                        const returnedJobAddress = job.jobAddress;
                        let activeJobAddress = returnedJobAddress;

                        // If jobAddress is a deployment ID (short), we need to get the actual job address
                        if (!activeJobAddress || activeJobAddress.length < 43) {
                            // Try to get the actual job address from the deployment
                            console.log(`[WS] Job address is deployment ID, fetching actual job address...`);
                            try {
                                const nosanaSvc = getNosanaService(credentialName);
                                if (nosanaSvc) {
                                    const jobStatus = await nosanaSvc.getJob(nosanaDeploymentId);
                                    if (jobStatus.jobAddress && jobStatus.jobAddress.length >= 43) {
                                        activeJobAddress = jobStatus.jobAddress;
                                        console.log(`[WS] Resolved actual job address: ${activeJobAddress}`);
                                    }
                                }
                            } catch (e) {
                                console.warn("[WS] Could not resolve job address");
                            }
                        }

                        // Fallback to deployment ID if we can't resolve job address
                        if (!activeJobAddress || activeJobAddress.length < 43) {
                            activeJobAddress = jobId;
                        }

                        const activeNodeAddress = nodeAddress || job.nodeAddress;

                        if (!activeNodeAddress) {
                            // Deployment not found or finished - fetch historical logs instead
                            console.log(`[WS] No active node address - deployment may be finished. Fetching historical logs...`);
                            ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Deployment appears to be finished. Fetching historical logs..." }));

                            try {
                                const logsData = await service.getJobLogs(jobId);
                                if (logsData.status === 'completed') {
                                    const result = logsData.result;
                                    const sendLogs = (logs: any) => {
                                        if (Array.isArray(logs)) {
                                            logs.forEach((l: any) => {
                                                const line = typeof l === 'string' ? l : (l.log || l.message);
                                                if (line) {
                                                    ws.send(JSON.stringify({ type: 'log', data: line }));
                                                } else if (l.logs) {
                                                    sendLogs(l.logs);
                                                }
                                            });
                                        }
                                    };
                                    if (result && typeof result === 'object') {
                                        const resAny = result as any;
                                        if (resAny.opStates && Array.isArray(resAny.opStates)) {
                                            resAny.opStates.forEach((op: any) => {
                                                if (op.logs) {
                                                    sendLogs(op.logs);
                                                }
                                            });
                                        } else if (resAny.logs) {
                                            sendLogs(resAny.logs);
                                        } else {
                                            sendLogs(result);
                                        }
                                    }
                                    ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] --- END OF HISTORICAL LOGS ---" }));
                                } else {
                                    ws.send(JSON.stringify({ type: 'log', data: "[SYSTEM] Historical logs are not available." }));
                                }
                            } catch (e: any) {
                                ws.send(JSON.stringify({ type: 'error', message: 'Could not fetch logs' }));
                            }
                            return;
                        }

                        console.log(`[WS] Subscribed to Nosana live logs: ${activeJobAddress} on node ${activeNodeAddress}`);
                        await streamer.connect(activeNodeAddress, activeJobAddress);
                    } catch (e: any) {
                        ws.send(JSON.stringify({ type: 'error', message: 'Failed to initialize logs' }));
                    }
                } else if (provider === 'akash') {
                    ws.send(JSON.stringify({ type: 'error', message: retiredProvider }));
                }
            }
        } catch (e) {
            ws.send(JSON.stringify({ type: "error", message: "Invalid log subscription" }));
        }
    });

    ws.on('close', () => {
        console.log("[WS] Client disconnected");
        if (streamer) {
            streamer.close();
            streamer = null;
        }
        // Clean up polling interval if exists
        if ((ws as any).pollInterval) {
            clearInterval((ws as any).pollInterval);
            (ws as any).pollInterval = null;
        }
    });
});

if (require.main === module) {
    server.listen(PORT, process.env.DEPIN_SIDECAR_HOST || '127.0.0.1', () => {
        console.log(`Nosana service listening on port ${PORT}`);
        const polling = setInterval(fetchConfigFromGateway, 10000);
        server.once('close', () => clearInterval(polling));
        void fetchConfigFromGateway();
    });
}
