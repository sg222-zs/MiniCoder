import { Component, type ReactNode } from "react";

/** Without it, a mistake in drawing leaves an empty page. The conversations are with the host and go on. */
export class Broken extends Component<{ children: ReactNode }, { error: Error | null }> {
  override state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  override render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="broken" role="alert">
        <h1>界面出错了</h1>
        <p>对话都在后台，没有受影响。重新加载后可以接着用。</p>
        <pre>{error.message}</pre>
        <button type="button" className="main" onClick={() => location.reload()}>重新加载</button>
      </div>
    );
  }
}
