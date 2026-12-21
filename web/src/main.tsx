import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, getToken, setToken } from "./api";
import { Benchmarks, Jobs, Settings, Waivers } from "./pages/Workspace";
import { ExecutionView } from "./pages/Execution";
import { PackageView } from "./pages/Package";
import { Product } from "./pages/Product";
import { Products } from "./pages/Products";
import { ReleaseView } from "./pages/Release";
import "./styles.css";

function useHash(): string[] {
  const [h, setH] = useState(location.hash);
  useEffect(() => {
    const f = () => setH(location.hash);
    addEventListener("hashchange", f);
    return () => removeEventListener("hashchange", f);
  }, []);
  return h.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
}

function Login({ onOk }: { onOk: (who: { workspace: string; name: string; role: string }) => void }) {
  const [t, setT] = useState("");
  const [err, setErr] = useState("");
  return (
    <div className="login">
      <h1>QA Agent</h1>
      <p className="muted">Evidence-based quality engineering · part of aiagentgalaxy</p>
      <input type="password" placeholder="workspace token (qa_…)" value={t} onChange={(e) => setT(e.target.value)} />
      <button
        onClick={async () => {
          setToken(t.trim());
          try {
            onOk(await api("/whoami"));
          } catch (e) {
            setToken("");
            setErr(String((e as Error).message));
          }
        }}
      >
        Sign in
      </button>
      {err && <p className="error">{err}</p>}
    </div>
  );
}

function App() {
  const [who, setWho] = useState<{ workspace: string; name: string; role: string } | null>(null);
  const route = useHash();
  useEffect(() => {
    // With a token, or on a local server started with `qa serve --no-auth`, whoami succeeds and the sign-in form is skipped.
    api("/whoami").then(setWho).catch(() => setToken(""));
  }, []);
  if (!who) return <Login onOk={setWho} />;
  const [top, pid, sub, id] = route;
  let page;
  if (top === "p" && pid && sub === "packages" && id) page = <PackageView pid={pid} run={id} />;
  else if (top === "p" && pid && sub === "executions" && id) page = <ExecutionView pid={pid} id={id} />;
  else if (top === "p" && pid && sub === "releases" && id) page = <ReleaseView pid={pid} id={id} />;
  else if (top === "p" && pid) page = <Product pid={pid} tab={sub || "start"} canWrite={who.role !== "viewer"} />;
  else if (top === "waivers") page = <Waivers who={who} />;
  else if (top === "jobs") page = <Jobs />;
  else if (top === "benchmarks") page = <Benchmarks />;
  else if (top === "settings") page = <Settings />;
  else page = <Products canWrite={who.role !== "viewer"} />;
  return (
    <div className="layout">
      <nav>
        <a className="brand" href="/">aiagentgalaxy</a>
        <div className="agent">QA Agent</div>
        <a href="#/">Products</a>
        <a href="#/waivers">Waivers</a>
        <a href="#/jobs">Jobs</a>
        <a href="#/benchmarks">Benchmarks</a>
        <a href="#/settings">Settings</a>
        <div className="who">
          {who.name} · {who.workspace} · {who.role}
          {getToken() && <button className="link" onClick={() => (setToken(""), setWho(null))}>sign out</button>}
        </div>
      </nav>
      <main>{page}</main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
