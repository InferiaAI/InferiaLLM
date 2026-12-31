import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import {
  Home,
  ArrowLeft,
} from "lucide-react";

export default function NotFound() {
  return (
    <div className="min-h-screen flex items-center justify-center bg-background">
      <div className="text-center space-y-6 px-4">
        <div className="space-y-2">
          <h1 className="text-9xl font-bold text-primary">404</h1>
          <h2 className="text-2xl font-semibold">Page Not Found</h2>
          <p className="text-muted-foreground max-w-md mx-auto">
            The page you're looking for doesn't exist or has been moved.
          </p>
        </div>
        
        <div className="flex items-center justify-center gap-4">
          <Button variant="outline" onClick={() => window.history.back()}>
            <ArrowLeft className="mr-2 h-4 w-4" />
            Go Back
          </Button>
          <Link to="/dashboard" className="inline-flex items-center rounded-md px-4 py-2 text-sm font-medium bg-ember-600 text-white hover:bg-ember-700">
              <Home className="mr-2 h-4 w-4" />
              Dashboard
          </Link>
        </div>
      </div>
    </div>
  );
}
