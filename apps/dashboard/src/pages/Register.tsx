import { Link } from "react-router-dom";
import { isExternalAuthMode } from "@/lib/authMode";
import { AuthHeading } from "./Auth/Fields";

export default function Register() {
  return (
    <>
      <AuthHeading title="Get access">
        {isExternalAuthMode()
          ? "Ask your administrator for access through your organization’s identity provider."
          : "Ask your administrator for an invitation. Open the link in your email to join your organization."}
      </AuthHeading>
      <Link to="/auth/login" className="block text-sm underline underline-offset-4">
        Back to sign in
      </Link>
    </>
  );
}
