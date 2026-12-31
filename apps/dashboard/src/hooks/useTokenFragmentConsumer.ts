import { useLayoutEffect } from "react";

import { consumeAccessTokenFragment } from "@/services/authService";
import { setAccessToken } from "@/lib/tokenStore";

/**
 * Parse `#access_token=...` from the URL fragment, store it in the in-memory
 * token store, and scrub the fragment from the address bar so the token
 * doesn't leak into history, the `Referer` header, or any analytics that
 * read `location.href`.
 *
 * Layout effects finish before AuthProvider's passive initialization effect.
 * A second mount sees a scrubbed URL, including in development Strict Mode.
 */
export function useTokenFragmentConsumer(): void {
  useLayoutEffect(() => {
    const token = consumeAccessTokenFragment();
    if (token) setAccessToken(token);
  }, []);
}
