import { useState } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Save } from "lucide-react"
import { toast } from "sonner"
import api from "@/lib/api"

interface DeploymentRateLimitProps {
    deploymentId: string
}

type RateLimit = { enabled: boolean; rpm?: number }

export default function DeploymentRateLimit({ deploymentId }: DeploymentRateLimitProps) {
    return <RateLimitEditor key={deploymentId} deploymentId={deploymentId} />
}

function RateLimitEditor({ deploymentId }: DeploymentRateLimitProps) {
    const client = useQueryClient()
    const queryKey = ["deployment-rate-limit", deploymentId]
    const [draft, updateConfig] = useState<RateLimit | null>(null)
    const [saving, setSaving] = useState(false)
    const policy = useQuery({
        queryKey,
        enabled: !!deploymentId,
        retry: false,
        gcTime: 0,
        queryFn: async ({ signal }): Promise<RateLimit> => {
            const { data } = await api.get<{ config_json: Partial<RateLimit> }>("/management/config/rate_limit", {
                params: { deployment_id: deploymentId }, signal,
            })
            const config = data?.config_json
            if (!config || typeof config !== "object" || Array.isArray(config) ||
                (config.enabled !== undefined && typeof config.enabled !== "boolean")) {
                throw new Error("Invalid rate limit policy")
            }
            return { ...config, enabled: config.enabled ?? Number(config.rpm) > 0 }
        },
    })
    if (policy.isError) return (
        <p role="alert">Could not load the rate limit. <button className="underline" disabled={policy.isFetching}
            onClick={() => void policy.refetch()}>Retry</button></p>
    )
    if (!policy.data) return <p role="status">Loading rate limit…</p>

    const config = draft ?? policy.data
    const valid = !config.enabled || (Number.isSafeInteger(config.rpm) && Number(config.rpm) > 0)
    const loading = policy.isFetching || saving
    const handleSave = async () => {
        if (!draft || !valid || loading) return
        setSaving(true)
        try {
            await api.post("/management/config", {
                policy_type: "rate_limit",
                deployment_id: deploymentId,
                config_json: config,
            })
            client.setQueryData(queryKey, config)
            updateConfig(null)
            toast.success("Rate limit saved")
        } catch {
            toast.error("Could not save the rate limit.")
        } finally {
            setSaving(false)
        }
    }

    return (
        <div className="space-y-6">
            <div className="bg-card rounded-lg border shadow-sm p-6">
                <div className="flex items-center justify-between mb-6">
                    <h3 className="font-mono text-sm font-bold uppercase tracking-wider flex items-center gap-2">
                        Rate Limit Configuration
                    </h3>
                    <button
                        onClick={handleSave}
                        disabled={loading || !draft || !valid}
                        className="flex items-center gap-2 bg-primary text-primary-foreground px-4 py-2 rounded-md text-sm font-medium hover:bg-primary/90 transition-colors"
                    >
                        <Save className="w-4 h-4" /> Save Changes
                    </button>
                </div>

                <div className="space-y-8">
                    <div className="flex items-center justify-between p-4 bg-muted/30 rounded-lg border">
                        <div>
                            <div className="font-medium text-sm">Enable Rate Limiting</div>
                            <div className="text-xs text-muted-foreground">Limit requests across this deployment.</div>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                            <input
                                type="checkbox"
                                className="sr-only peer"
                                aria-label="Enable rate limiting"
                                disabled={loading}
                                checked={config.enabled}
                                onChange={(e) => updateConfig({ ...config, enabled: e.target.checked })}
                            />
                            <div className="w-11 h-6 bg-muted peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-primary/20 rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-background after:border-border after:border after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-primary"></div>
                        </label>
                    </div>

                    {config.enabled && (
                        <div className="grid gap-2">
                            <label htmlFor="deployment-rpm" className="text-sm font-medium">Requests Per Minute (RPM)</label>
                            <input
                                type="number"
                                className="flex h-10 w-full rounded-md border border-input bg-card text-foreground px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                                id="deployment-rpm" disabled={loading} aria-invalid={!valid}
                                value={config.rpm ?? ""}
                                onChange={(e) => updateConfig({ ...config, rpm: e.target.value ? e.target.valueAsNumber : undefined })}
                                min={1}
                            />
                            <p className="text-xs text-muted-foreground">Enter a positive whole number.</p>
                        </div>
                    )}
                </div>
            </div>
        </div>
    )
}
