import { Component, type ErrorInfo, type ReactNode } from "react";
import { getLocale, translate } from "../i18n/core";

/** Keeps one broken page from blanking the whole app. Give it a `key` to reset on navigation. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    const locale = getLocale();
    return (
      <div className="state state-error" role="alert">
        <p><strong>{translate(locale, "state.crashed")}</strong></p>
        <p className="muted">{translate(locale, "state.crashedHint")}</p>
        <button type="button" className="btn" onClick={() => window.location.reload()}>
          {translate(locale, "state.reload")}
        </button>
      </div>
    );
  }
}
