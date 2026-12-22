import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props {
  children: ReactNode
}

interface State {
  error: Error | null
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('StellarWeaver UI error boundary caught:', error, info.componentStack)
  }

  render() {
    if (this.state.error) {
      return (
        <main className="auth-shell" role="alert">
          <div className="auth-card">
            <h1>界面遇到意外错误</h1>
            <p className="muted">{this.state.error.message || '发生了未预期的渲染异常。'}</p>
            <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
              <button
                type="button"
                className="primary"
                onClick={() => this.setState({ error: null })}
              >
                重试渲染
              </button>
              <button type="button" onClick={() => window.location.reload()}>
                刷新页面
              </button>
            </div>
          </div>
        </main>
      )
    }
    return this.props.children
  }
}
