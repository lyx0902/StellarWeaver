import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Benchmark site error boundary caught:", error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      return (
        <main className="page-shell">
          <div className="card">
            <div className="empty-state">
              <div style={{ fontWeight: 600, marginBottom: 8 }}>Something went wrong rendering this view</div>
              <div className="mono" style={{ fontSize: 12, marginBottom: 12 }}>
                {this.state.error.message}
              </div>
              <button type="button" className="btn" onClick={() => this.setState({ error: null })}>
                Retry
              </button>
            </div>
          </div>
        </main>
      );
    }
    return this.props.children;
  }
}
