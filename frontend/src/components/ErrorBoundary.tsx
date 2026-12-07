import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = { children: ReactNode };
type State = { error: Error | null };

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("UI ErrorBoundary caught:", error, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.error) {
      return (
        <div
          style={{
            minHeight: "100vh",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 24,
            fontFamily: "var(--font-sans, sans-serif)",
          }}
        >
          <div className="dash-card" style={{ maxWidth: 460, width: "100%" }}>
            <h2 style={{ marginTop: 0 }}>Произошла ошибка интерфейса</h2>
            <p className="dash-muted">
              {this.state.error.message || "Непредвиденный сбой отображения."}
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn"
                onClick={() => window.location.reload()}
              >
                Перезагрузить страницу
              </button>
              <button
                type="button"
                className="btn secondary"
                onClick={() => {
                  try {
                    sessionStorage.clear();
                  } catch {
                    /* ignore */
                  }
                  window.location.href = "/";
                }}
              >
                Сбросить сессию
              </button>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
