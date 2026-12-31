import { Link } from "react-router-dom";
import { Cloud, ChevronRight, Database } from "lucide-react";

export default function ProviderCategories() {
    const categories = [
        {
            id: "cloud",
            title: "Compute providers",
            description: "View available compute and who manages access.",
            icon: Cloud,
        },
        {
            id: "huggingface",
            title: "Hugging Face",
            description: "Manage access to gated and private models.",
            icon: Database,
        },
    ];

    return (
        <div className="max-w-5xl mx-auto space-y-8">
            <div>
                <h1 className="text-2xl font-semibold tracking-tight">Integrations</h1>
            </div>

            <div className="divide-y rounded-md border border-border bg-card">
                {categories.map((category) => (
                    <Link
                        key={category.id}
                        to={`/dashboard/settings/providers/${category.id}`}
                        className="flex items-start gap-4 p-4 hover:bg-muted/50 transition-colors text-left group"
                    >
                        <div className="pt-1 text-muted-foreground">
                            <category.icon className="w-5 h-5" aria-hidden="true" />
                        </div>
                        <div className="flex-1">
                            <h3 className="font-semibold text-base flex items-center gap-2">
                                {category.title}
                                <ChevronRight className="w-4 h-4 ml-auto text-muted-foreground" aria-hidden="true" />
                            </h3>
                            <p className="text-sm text-muted-foreground mt-1">
                                {category.description}
                            </p>
                        </div>
                    </Link>
                ))}
            </div>
        </div>
    );
}
