# Writing a plugin

A plugin turns a quality capability into something the kernel can run. It discovers, generates, validates,
builds a sandbox job, and normalizes evidence into results. Third-party plugins run **out of process**: your
code never shares a process with the platform.

## 1. Implement the interface

`examples/plugins/insecure_defaults/plugin.py` is a complete example: about 80 lines that grep for insecure
defaults inside the sandbox.

```python
class MyPlugin:
    meta = PluginMeta(id="my-plugin", version="0.1.0", api_version="0.1", capabilities=["sast"], domains=["D"],
                      permissions=PermissionManifest(safety_class=SafetyClass.BENIGN, network_hosts=[]), image="alpine:3.20")
    def health_check(self) -> Health: ...
    def discover(self, repo: Path) -> Detection: ...
    def generate(self, plan: dict, conventions: dict, mode: str) -> Bundle: ...     # files + tests {id: {capability_id, ...}}
    def validate(self, bundle: Bundle) -> ValidationResult: ...
    def build_job(self, bundle, env, workspace_id, product_id) -> ExecutionJob: ... # container image; /src read-only, /work writable
    def normalize(self, job, evidence, read) -> list[ExecutionResult]: ...          # never PASS without evidence
    def cleanup(self, job) -> ValidationResult: ...

if __name__ == "__main__":
    serve(MyPlugin())            # plugins._sdk.rpc: JSON-RPC 2.0 over stdio
```

## 2. Rules the host enforces

The platform enforces these regardless of what the plugin says:

- Jobs run a **container image**, as non-root, on a read-only root, with **no network**. Any egress must be
  declared in `network_hosts` and allowed by the environment.
- A job's safety class cannot exceed the manifest. Disruptive and destructive jobs need an approval with a
  TTL, and never run in production.
- A plugin cannot choose the source mount, inject undeclared secret-like environment variables, claim to be
  first-party, or report capabilities it did not declare.
- Results can only cite evidence the kernel collected. The verifier re-derives outcomes from that evidence:
  a result that disagrees is **CONTRADICTED**.

## 3. Certify

```bash
qa plugins certify --command "python path/to/plugin.py"            # interface, manifest, vacuous-pass and garbage checks
qa plugins certify --command "python path/to/plugin.py" --sandbox  # also runs the job in the kernel without network
```

Certification fails when any of these happen:

- `normalize` returns PASS for empty or garbage evidence;
- `build_job` leaves the manifest;
- capabilities are not in the registry;
- a call crashes or hangs (each call has a timeout).

To isolate the plugin process itself, run its command inside a container:
`--command "docker run -i --rm --network none --read-only my-plugin:1"`.
