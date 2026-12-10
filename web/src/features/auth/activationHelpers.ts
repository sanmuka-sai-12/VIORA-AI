import type { NormalizedApiError } from "../../api/client";

export interface ActivationValidationResult {
  valid: boolean;
  error?: string;
}

export interface ActivationSubmitResult {
  ok: boolean;
  activationToken: string;
  clearTokenHash: boolean;
  error?: string;
}

type ErrorNormalizer = (
  error: unknown,
  status: number,
  fallbackMessage?: string,
) => NormalizedApiError;

function fallbackNormalizeError(
  error: unknown,
  status: number,
  fallbackMessage = "Request failed",
): NormalizedApiError {
  if (error && typeof error === "object") {
    const record = error as { code?: unknown; message?: unknown; request_id?: unknown };
    if (typeof record.code === "string" && typeof record.message === "string") {
      return {
        status,
        code: record.code,
        message: record.message,
        requestId: typeof record.request_id === "string" ? record.request_id : undefined,
      };
    }
  }
  return {
    status,
    code: status >= 500 ? "server_error" : "request_failed",
    message: fallbackMessage,
  };
}

export function extractInvitationTokenHashFromHref(href: string): string {
  try {
    const url = new URL(href);
    const hashParams = new URLSearchParams(url.hash.startsWith("#") ? url.hash.slice(1) : url.hash);
    const tokenType = hashParams.get("type");
    if (tokenType && tokenType !== "invite") {
      return "";
    }
    return (hashParams.get("token_hash") ?? "").trim();
  } catch {
    return "";
  }
}

export function clearUrlFragmentAndQuery(win: Pick<Window, "location" | "history"> | undefined): void {
  if (!win) return;
  if (win.location.hash || win.location.search) {
    win.history.replaceState({}, "", win.location.pathname);
  }
}

export function validateActivationSubmission(params: {
  tokenHash: string;
  activationToken: string;
  password: string;
  confirmPassword: string;
}): ActivationValidationResult {
  if (!params.activationToken && !params.tokenHash) {
    return {
      valid: false,
      error: "Missing or invalid invitation link. Open the link from your email again.",
    };
  }
  if (params.password.length < 12 || params.password.length > 1024) {
    return {
      valid: false,
      error: "Password must contain 12 to 1024 characters.",
    };
  }
  if (params.password !== params.confirmPassword) {
    return {
      valid: false,
      error: "Passwords do not match.",
    };
  }
  return { valid: true };
}

export function buildApiEndpoint(path: string, baseUrl?: string): string {
  const envApiUrl =
    typeof import.meta !== "undefined" && import.meta.env
      ? (import.meta.env.VITE_API_URL as string | undefined)
      : undefined;
  const resolvedBase = (baseUrl ?? envApiUrl ?? "").replace(/\/+$/, "");
  return `${resolvedBase}${path}`;
}

export async function submitManagedActivation(params: {
  tokenHash: string;
  activationToken: string;
  password: string;
  baseUrl?: string;
  fetchFn?: typeof globalThis.fetch;
  normalizeError?: ErrorNormalizer;
}): Promise<ActivationSubmitResult> {
  const fetchImpl = params.fetchFn ?? globalThis.fetch;
  const normalizeErr = params.normalizeError ?? fallbackNormalizeError;
  let currentActivationToken = params.activationToken;
  let clearTokenHash = false;

  try {
    if (!currentActivationToken) {
      const verifyRes = await fetchImpl(
        buildApiEndpoint("/api/v1/auth/invitations/verify", params.baseUrl),
        {
          method: "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            "X-Viora-CSRF": "1",
          },
          body: JSON.stringify({ token_hash: params.tokenHash }),
        },
      );
      if (!verifyRes.ok) {
        let errBody: unknown = null;
        try {
          errBody = await verifyRes.json();
        } catch {
          errBody = null;
        }
        const normalized = normalizeErr(
          errBody,
          verifyRes.status,
          "Invalid or expired invitation token.",
        );
        return {
          ok: false,
          activationToken: "",
          clearTokenHash: false,
          error: normalized.message,
        };
      }
      const verifyData = (await verifyRes.json()) as { activation_token?: string };
      if (!verifyData.activation_token) {
        return {
          ok: false,
          activationToken: "",
          clearTokenHash: false,
          error: "Invalid activation verification response.",
        };
      }
      currentActivationToken = verifyData.activation_token;
      clearTokenHash = true;
    }

    const completeRes = await fetchImpl(
      buildApiEndpoint("/api/v1/auth/invitations/complete", params.baseUrl),
      {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Viora-CSRF": "1",
        },
        body: JSON.stringify({
          activation_token: currentActivationToken,
          new_password: params.password,
        }),
      },
    );
    if (!completeRes.ok) {
      let errBody: unknown = null;
      try {
        errBody = await completeRes.json();
      } catch {
        errBody = null;
      }
      const normalized = normalizeErr(
        errBody,
        completeRes.status,
        "Unable to complete account activation.",
      );
      return {
        ok: false,
        activationToken: currentActivationToken,
        clearTokenHash,
        error: normalized.message,
      };
    }

    return {
      ok: true,
      activationToken: "",
      clearTokenHash: true,
    };
  } catch {
    return {
      ok: false,
      activationToken: currentActivationToken,
      clearTokenHash,
      error: "Unable to reach the authentication service. Please try again.",
    };
  }
}
