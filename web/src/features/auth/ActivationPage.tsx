import { useEffect, useState, type FormEvent } from "react";
import { normalizeApiError } from "../../api/client";
import { AlertBanner, FormField, SectionCard } from "../../components/common/UiPrimitives";
import {
  clearUrlFragmentAndQuery,
  extractInvitationTokenHashFromHref,
  submitManagedActivation,
  validateActivationSubmission,
} from "./activationHelpers";

interface ActivationPageProps {
  initialTokenHash?: string;
  onClearTokenHash?: () => void;
  onNavigateLogin: () => void;
}

function readInitialTokenHash(): string {
  if (typeof window === "undefined") return "";
  return extractInvitationTokenHashFromHref(window.location.href);
}

export function ActivationPage({
  initialTokenHash,
  onClearTokenHash,
  onNavigateLogin,
}: ActivationPageProps) {
  const [tokenHash, setTokenHash] = useState<string>(
    () => initialTokenHash || readInitialTokenHash(),
  );
  const [activationToken, setActivationToken] = useState<string>("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activated, setActivated] = useState(false);

  useEffect(() => {
    if (initialTokenHash && !tokenHash && !activationToken && !activated) {
      setTokenHash(initialTokenHash);
    }
  }, [initialTokenHash, tokenHash, activationToken, activated]);

  useEffect(() => {
    clearUrlFragmentAndQuery(typeof window === "undefined" ? undefined : window);
  }, []);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const validation = validateActivationSubmission({
      tokenHash,
      activationToken,
      password,
      confirmPassword,
    });
    if (!validation.valid) {
      setError(validation.error ?? "Invalid activation request.");
      return;
    }

    setSubmitting(true);
    try {
      const result = await submitManagedActivation({
        tokenHash,
        activationToken,
        password,
        normalizeError: normalizeApiError,
      });
      if (result.activationToken !== activationToken) {
        setActivationToken(result.activationToken);
      }
      if (result.clearTokenHash) {
        setTokenHash("");
        onClearTokenHash?.();
      }
      if (!result.ok) {
        setError(result.error ?? "Unable to complete account activation.");
        return;
      }

      setActivationToken("");
      setTokenHash("");
      onClearTokenHash?.();
      setPassword("");
      setConfirmPassword("");
      setActivated(true);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div style={{ maxWidth: "460px", margin: "2rem auto" }}>
      <SectionCard
        title="Activate Managed Account"
        subtitle="Confirm your invitation and set a password to activate your institutional membership."
      >
        {activated ? (
          <div className="viora-stack">
            <AlertBanner
              tone="success"
              title="Account activated"
              message="Your password has been set and your membership is now active. Sign in to access your workspace."
            />
            <button
              type="button"
              className="viora-btn viora-btn-primary"
              onClick={onNavigateLogin}
            >
              Go to Sign In
            </button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="viora-stack" noValidate>
            {error && (
              <AlertBanner
                tone="error"
                title="Activation failed"
                message={error}
              />
            )}

            {!tokenHash && !activationToken && (
              <AlertBanner
                tone="warning"
                title="Invitation token missing"
                message="Open your invitation email link directly, or request a new invitation from your institution head."
              />
            )}

            <FormField label="New password (12+ characters)" htmlFor="activate-password">
              <input
                id="activate-password"
                type="password"
                className="viora-input"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                disabled={submitting || (!tokenHash && !activationToken)}
                required
              />
            </FormField>

            <FormField label="Confirm password" htmlFor="activate-confirm">
              <input
                id="activate-confirm"
                type="password"
                className="viora-input"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                disabled={submitting || (!tokenHash && !activationToken)}
                required
              />
            </FormField>

            <button
              type="submit"
              className="viora-btn viora-btn-primary"
              disabled={submitting || (!tokenHash && !activationToken)}
            >
              {submitting ? "Activating..." : "Activate Account"}
            </button>

            <button
              type="button"
              className="viora-btn"
              onClick={onNavigateLogin}
              disabled={submitting}
            >
              Back to Sign In
            </button>
          </form>
        )}
      </SectionCard>
    </div>
  );
}
