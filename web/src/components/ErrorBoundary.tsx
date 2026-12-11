// SPDX-License-Identifier: AGPL-3.0-or-later
import { Component, type ErrorInfo, type ReactNode } from "react";

interface State {
  failed: boolean;
}

/** If the page itself breaks, say so and offer a reload instead of leaving
 * an empty screen. Nothing unsaved is sent anywhere. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Only to this browser's console, for a bug report.
    console.error("Ops page error:", error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <main className="page">
        <div className="banner" data-tone="critical" role="alert">
          Something went wrong on this page. Unsaved layout changes are lost; everything saved on the hub is
          unaffected.{" "}
          <button className="button" onClick={() => window.location.reload()}>
            Reload
          </button>
        </div>
      </main>
    );
  }
}
