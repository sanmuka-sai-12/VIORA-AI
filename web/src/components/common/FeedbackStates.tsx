import type React from "react";

export function SkeletonBlock({
  width = "100%",
  height = "1rem",
  radius = "var(--radius-sm)",
}: {
  width?: string;
  height?: string;
  radius?: string;
}) {
  return (
    <div
      className="viora-skeleton"
      aria-hidden="true"
      style={{ width, height, borderRadius: radius }}
    />
  );
}

export function LoadingSpinner({
  message = "Loading...",
}: {
  message?: string;
}) {
  return (
    <div className="viora-loading-panel" role="status" aria-live="polite">
      <div className="viora-spinner" aria-hidden="true" />
      <div className="viora-loading-label">{message}</div>
      <div className="viora-skeleton-lines" aria-hidden="true">
        <SkeletonBlock width="72%" height="12px" />
        <SkeletonBlock width="48%" height="12px" />
      </div>
    </div>
  );
}

export function ErrorState({
  title = "Error loading content",
  message,
  onRetry,
}: {
  title?: string;
  message?: string;
  onRetry?: () => void;
}) {
  return (
    <div role="alert" className="viora-state-panel is-error">
      <h3 className="viora-state-title is-error">{title}</h3>
      {message && <p className="viora-state-desc">{message}</p>}
      {onRetry && (
        <button type="button" className="viora-btn viora-btn-sm" onClick={onRetry}>
          Try Again
        </button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div role="status" className="viora-state-panel">
      <h3 className="viora-state-title">{title}</h3>
      <p className="viora-state-desc">{description}</p>
      {action}
    </div>
  );
}
