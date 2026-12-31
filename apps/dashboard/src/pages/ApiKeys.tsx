
import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import api from "@/lib/api"
import { toast } from "sonner"
import { Key, Plus, Copy } from "lucide-react"
import { Pagination } from "@/components/ui/Pagination"
import { useAuth } from "@/context/AuthContext"
import type { AxiosError } from "axios"

interface ApiKey {
    id: string
    name: string
    prefix: string
    is_active: boolean
    created_at: string
}

interface ApiKeyCreated extends ApiKey {
    secret_key: string
}

export default function ApiKeys() {
    const { user } = useAuth()
    return <KeyList key={JSON.stringify([user?.org_id, user?.user_id])} />
}

function KeyList() {
    const { user, hasPermission } = useAuth()
    const canCreateKey = hasPermission("api_key:create")
    const canRevokeKey = hasPermission("api_key:revoke")

    const [showAdd, setShowAdd] = useState(false)
    const [newKeyData, setNewKeyData] = useState<ApiKeyCreated | null>(null)

    // Pagination
    const [currentPage, setCurrentPage] = useState(1)
    const [pageSize, setPageSize] = useState(20)

    // Form
    const [name, setName] = useState("")

    const getErrorDetail = (error: unknown, fallback: string): string | null => {
        const apiError = error as AxiosError<{ detail?: string }>
        if (apiError.response?.status === 403) return null
        return apiError.response?.data?.detail || fallback
    }

    const list = useQuery({
        queryKey: ["api-keys", user?.org_id, user?.user_id, currentPage, pageSize],
        queryFn: async ({ signal }) => {
            const skip = (currentPage - 1) * pageSize
            const { data, headers } = await api.get<ApiKey[]>("/management/api-keys", {
                params: { skip, limit: pageSize }, signal,
            })
            if (!Array.isArray(data)) throw new Error("Invalid key list")
            const count = headers["x-total-count"]
            // A short first page is the only complete list we can infer on older gateways.
            const total = count == null && !skip && data.length < pageSize ? data.length : Number(count)
            if (!Number.isSafeInteger(total) || total < 0 || data.length !== Math.max(0, Math.min(pageSize, total - skip))) {
                throw new Error("Missing or inconsistent key count")
            }
            return { keys: data, total }
        },
        gcTime: 0,
        retry: false,
    })
    const loading = list.isFetching
    const keys = list.data?.keys ?? []
    const totalItems = list.data?.total ?? 0

    const handleCreate = async (e: React.FormEvent) => {
        e.preventDefault()
        if (!canCreateKey) {
            toast.error("You don't have permission to create API keys")
            return
        }
        try {
            const { data } = await api.post("/management/api-keys", { name })
            setNewKeyData(data)
            toast.success("API Key created")
            setShowAdd(false)
            setName("")
            void list.refetch()
        } catch (error) {
            const message = getErrorDetail(error, "Failed to create key")
            if (message) toast.error(message)
        }
    }

    const copyToClipboard = async (text: string) => {
        await navigator.clipboard.writeText(text)
        toast.success("Copied to clipboard")
    }

    return (
        <div className="space-y-6">
            <div className="flex items-center justify-between">
                <h2 className="text-3xl font-bold tracking-tight">API Keys</h2>
                {canCreateKey && (
                    <button
                        onClick={() => setShowAdd(!showAdd)}
                        className="px-4 py-2 bg-primary text-primary-foreground rounded-md text-sm font-medium flex items-center gap-2"
                    >
                        <Plus className="w-4 h-4" /> Create Key
                    </button>
                )}
            </div>

            {/* Creation Modal / Inline */}
            {showAdd && (
                <div className="p-6 bg-card rounded-xl border shadow-sm animate-in fade-in slide-in-from-top-4 mb-6">
                    <h3 className="text-lg font-medium mb-4">Create New API Key</h3>
                    <form onSubmit={handleCreate} className="space-y-4 max-w-lg">
                        <div>
                            <label className="block text-sm font-medium mb-1">Key Name</label>
                            <input
                                className="w-full p-2 border rounded-md bg-background"
                                placeholder="e.g. My App Prod"
                                value={name}
                                onChange={e => setName(e.target.value)}
                                required
                            />
                        </div>
                        <div className="flex justify-end gap-2">
                            <button type="button" onClick={() => setShowAdd(false)} className="px-4 py-2 text-sm">Cancel</button>
                            <button type="submit" className="px-4 py-2 bg-primary text-primary-foreground rounded-md text-sm">Create</button>
                        </div>
                    </form>
                </div>
            )}

            {/* Success Display */}
            {newKeyData && (
                <div className="p-6 bg-green-50/10 border-green-500/20 border rounded-xl mb-6">
                    <h3 className="text-lg font-medium text-green-500 mb-2">Key Created Successfully</h3>
                    <p className="text-sm text-muted-foreground mb-4">Copy this key now. You won't be able to see it again.</p>
                    <div className="flex items-center gap-2 p-3 bg-muted rounded-md border font-mono text-sm break-all">
                        <span className="flex-1">{newKeyData.secret_key}</span>
                        <button onClick={() => copyToClipboard(newKeyData.secret_key)} className="p-2 hover:bg-background rounded-md">
                            <Copy className="w-4 h-4" />
                        </button>
                    </div>
                    <button onClick={() => setNewKeyData(null)} className="mt-4 text-sm underline">Done</button>
                </div>
            )}

            {list.isError && !loading ? (
                <p role="alert">Could not load API keys. <button className="underline" onClick={() => void list.refetch()}>Retry</button></p>
            ) : loading ? (
                <div className="space-y-3">
                    {[...Array(3)].map((_, i) => <div key={i} className="h-14 bg-muted animate-pulse rounded-lg" />)}
                </div>
            ) : (
                <div className="border rounded-xl bg-card overflow-hidden shadow-sm">
                    <table className="w-full text-sm text-left">
                        <thead className="bg-muted/50 text-muted-foreground border-b dark:bg-muted/20">
                            <tr>
                                <th className="px-6 py-3 font-medium">Name</th>
                                <th className="px-6 py-3 font-medium">Key Prefix</th>
                                <th className="px-6 py-3 font-medium">Created On</th>
                                <th className="px-6 py-3 font-medium">Status</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y">
                            {keys.map(key => (
                                <tr key={key.id} className="bg-background hover:bg-muted/50 dark:hover:bg-muted/10 transition-colors">
                                    <td className="px-6 py-4 font-medium flex items-center gap-2 text-foreground">
                                        <Key className="w-4 h-4 text-purple-500 dark:text-purple-400" />
                                        {key.name}
                                    </td>
                                    <td className="px-6 py-4 font-mono text-xs text-muted-foreground">{key.prefix}...</td>
                                    <td className="px-6 py-4 text-muted-foreground text-xs">{new Date(key.created_at).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}</td>
                                    <td className="px-6 py-4 flex items-center justify-between">
                                        <span className={`inline-flex items-center px-2.5 py-1 rounded bg-background border text-xs font-medium shadow-sm ${key.is_active ? 'border-ember-500/20 text-ember-600 dark:text-ember-400 bg-ember-500/10' : 'border-red-500/20 text-red-600 dark:text-red-400 bg-red-500/10'}`}>
                                            {key.is_active ? 'Active' : 'Revoked'}
                                        </span>
                                        {key.is_active && canRevokeKey && (
                                            <button
                                                onClick={async () => {
                                                    if (confirm("Are you sure you want to revoke this key? It will stop working immediately.")) {
                                                        try {
                                                            await api.delete(`/management/api-keys/${key.id}`)
                                                            toast.success("API Key revoked")
                                                            void list.refetch()
                                                        } catch (e) {
                                                            const message = getErrorDetail(e, "Failed to revoke key")
                                                            if (message) toast.error(message)
                                                        }
                                                    }
                                                }}
                                                className="text-xs text-destructive hover:underline ml-4"
                                            >
                                                Revoke
                                            </button>
                                        )}
                                    </td>
                                </tr>
                            ))}
                            {keys.length === 0 && (
                                <tr>
                                    <td colSpan={4} className="p-12 text-center text-muted-foreground">
                                        <div className="flex flex-col items-center gap-2">
                                            <Key className="w-10 h-10 opacity-30" />
                                            {currentPage > 1 ? (
                                                <button className="underline" onClick={() => setCurrentPage(1)}>Back to the first page</button>
                                            ) : (
                                                <>
                                                    <p className="font-medium">No API keys yet</p>
                                                    <p className="text-xs">Create an API key to start making inference requests.</p>
                                                </>
                                            )}
                                        </div>
                                    </td>
                                </tr>
                            )}
                        </tbody>
                    </table>
                </div>
            )}

            {/* Pagination */}
            {!loading && !list.isError && keys.length > 0 && (
                <Pagination
                    currentPage={currentPage}
                    totalPages={Math.ceil(totalItems / pageSize)}
                    onPageChange={setCurrentPage}
                    pageSize={pageSize}
                    onPageSizeChange={(size) => {
                        setPageSize(size)
                        setCurrentPage(1)
                    }}
                    totalItems={totalItems}
                />
            )}
        </div>
    )
}
