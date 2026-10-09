# Sandboxed simulator agent (OpenShell)

This deployment runs the existing Nimbus Python agent in **OpenShell 0.1.2**.
NemoClaw is a managed agent reference stack above OpenShell; it is not required
for this custom workload. Nothing here enables hardware operation.

## Recommended boundary

```text
OpenShell sandbox                     Trusted control/gateway host
+---------------------------+         +-----------------------------+
| Agent and model/tool loop |-- HTTPS->| Restricted MCP TLS bridge   |
| Read-only grounding docs  |         | Loopback Nimbus coordinator |
| Writable scratch          |         | Independent operator console|
+-------------+-------------+         | Audit and synthetic artifacts|
              |                       +-----------------------------+
       Approved inference                  No hardware in this milestone
       endpoint / credential proxy
```

The coordinator, approval console, server credentials, artifacts and bridge
private key stay **outside** the sandbox. Do not mount the repository, home
directory, acquisition storage, Docker socket, instrument NIC or devices.
Do not use host networking or a privileged container.

The image contains only the agent-client code, not microscope clients or server
code. It packages `llm.md` read-only for future grounding; the current agent
does not automatically load it. Dependencies are installed at image build, not
at runtime. Pin the base image digest and resolved Python dependencies in the
site's qualified build before operational deployment.

## Host setup

1. Install/configure an OpenShell gateway with a supported container runtime and
   Landlock-capable Linux workload environment. Review NVIDIA's
   [requirements](https://docs.nvidia.com/openshell/about/support-matrix).
2. Start `nimbus agent-simulator` in the independent host operator terminal,
   using the [existing private credentials procedure](../../src/nimbus/agent/README.md).
   Begin with a dedicated agent that has only `read` permission.
3. Supply a site-issued TLS certificate for `host.openshell.internal`, its
   private key, and a client trust bundle. Restrict bridge ingress with the host
   firewall to the OpenShell sandbox/gateway network. The host alias names the
   **gateway host**, which must also reach the coordinator.
4. In a separate host terminal, run:

```bash
python -m nimbus.agent.bridge \
  --bind YOUR_PRIVATE_GATEWAY_INTERFACE_IP \
  --authority host.openshell.internal:8766 \
  --cert /private/path/bridge-cert.pem --key /private/path/bridge-key.pem
```

The bridge always forwards to `http://127.0.0.1:8765/mcp` (change only the
explicit `--upstream-port` if necessary). It refuses browser origins, query
strings, other hosts/paths/methods, redirects and oversized payloads. It
preserves bearer authentication; Nimbus still decides identity and permissions.
No arbitrary proxy target or operator endpoint exists. It buffers bounded JSON
responses for the current stateless, JSON-response MCP service; it is **not**
a general SSE/streaming proxy.

The coordinator's loopback binding, resource identity and Host checks remain
unchanged. The bridge rewrites the upstream Host and discards caller-supplied
forwarding headers and cookies. Use a separate account/service configuration
for the bridge and keep its private key inaccessible to agents.

## Build, credentials and policy

Build from the repository root on the gateway's container engine:

```bash
docker build -f deployment/openshell/Dockerfile -t nimbus-agent:local .
```

The Dockerfile copies only selected files into the image. Keep credentials
outside the build context; do not add secrets to the repository.

Review the profiles and policy before importing them:

```bash
openshell profile lint -f deployment/openshell/mcp-profile.yaml
openshell profile lint -f deployment/openshell/local-model-profile.yaml
openshell profile import -f deployment/openshell/mcp-profile.yaml
openshell profile import -f deployment/openshell/local-model-profile.yaml
openshell provider create --name nimbus-observer --type nimbus-mcp --from-existing
openshell provider create --name nimbus-local --type nimbus-local-model
```

Provision `NIMBUS_MCP_TOKEN` in the **host's** secret environment before provider
creation, never through `--env`, prompts or shell literals. The provider stores
one agent's token, not the coordinator's whole credentials file. OpenShell
supplies an opaque placeholder and substitutes it only at the profile's MCP
endpoint. The application accepts that placeholder only with
`--sandbox-mcp-url`. No real credential needs to enter the agent container.

The base policy has no network grants. The two attached profiles add only the
MCP bridge and host inference paths for `/usr/local/bin/python3.12`. They do
not authorize instrument ports, package registries or general Internet access.
Filesystem enforcement is a hard requirement; run as UID/GID 1000. Keep policy
proposal approval **manual** and inspect the effective policy after attachment.

Create a sandbox shell, upload **public certificates only**, then run the agent:

```bash
openshell sandbox create --name nimbus-observer \
  --from nimbus-agent:local --policy deployment/openshell/policy.yaml \
  --provider nimbus-observer --provider nimbus-local \
  --approval-mode manual --cpu 1 --memory 1Gi -- /bin/sh

# From another host terminal, using a site-reviewed bundle that trusts both
# the bridge and OpenShell's TLS-inspection CA:
openshell sandbox upload nimbus-observer /public/path/client-ca.pem /scratch/client-ca.pem
openshell sandbox exec --name nimbus-observer -- python -m nimbus.agent_app \
  --sandbox-mcp-url https://host.openshell.internal:8766/mcp \
  --mcp-ca-bundle /scratch/client-ca.pem \
  --model-ca-bundle /scratch/client-ca.pem \
  --model-url http://host.openshell.internal:8000/v1 \
  --host-model --model YOUR_TOOL_CAPABLE_MODEL
```

The local inference server must be reachable on the approved gateway interface,
not merely host loopback; restrict its ingress as well. No GPU is needed in
the agent sandbox. Model serving remains a separate host/site service.

HTTP clients keep `trust_env=False`; OpenShell's transparent policy/credential
proxy is not configured via ordinary `HTTP_PROXY` variables. Verify this path
with the site's actual gateway and trust chain. There is no TLS-disable flag.

## Site-owned model selection

For approved GWDG inference, import `gwdg-profile.yaml`, provision
`NIMBUS_MODEL_API_KEY` through the host provider store, create a provider of
type `nimbus-gwdg`, and attach it **instead of** `nimbus-local`. Run the same
agent with:

```text
--model-url https://chat-ai.academiccloud.de/v1
--model YOUR_GWDG_MODEL_ID --allow-remote-model
```

Omit `--host-model` for hosted inference. For a frontier provider, create a
separate profile naming its exact host, API path, credential and allowed binary,
and choose its model ID. Never repoint a credential profile at another host.
OpenAI-compatible Chat Completions tool calling uses the existing adapter;
other native APIs need a `Provider` adapter.

Provider approval is not permission to send confidential specimen information.
Each site owns endpoint authorization, data policy, credentials and model
qualification. Nimbus's action permissions and independent approval do not
change with model capability. A permitted inference endpoint receives the
prompt and filtered context. Sandboxing does not anonymize those data.

## Qualification and limits

Before trusting a deployment, demonstrate and inspect policy logs for:

- Authenticated read-only MCP and the approved inference endpoint working.
- Invalid MCP credentials refused; no agent approval tool.
- Application/grounding files unwritable; operator secrets and archives absent.
- Instrument destinations, host MCP port 8765, unapproved hosts and model paths
  denied by effective network policy.
- Acquisition, if explicitly enabled for a separately permissioned simulator
  agent, remaining pending until the **host** operator approves.
- Agent exit leaving the coordinator and audit healthy.

Do not automatically restart/replay acquisition prompts. Request deduplication
is not yet durable across agent invocations; the trusted coordinator enforces
shared session budgets, but a restarted agent can request a new pending action.
Persistent idempotency is a prerequisite for future hardware/retrying workers.

Tests:

```bash
python -m pytest -q tests/test_agent_sandbox.py tests/test_agent_app.py \
  tests/test_agent_cli.py tests/test_agent_mcp.py tests/test_agent_control.py
```

These cover connector and bridge behavior, not kernel sandbox isolation.
An installed OpenShell CLI alone does not establish a working gateway.
The development environment had OpenShell 0.1.2 but no responsive gateway or
container engine; image build, effective policy, credential substitution and
isolation therefore require qualification on the deployment host.

References: [custom workloads](https://docs.nvidia.com/openshell/about/run-your-first-agent),
[policy schema](https://docs.nvidia.com/openshell/how-it-works/policies/schema),
[provider custody](https://docs.nvidia.com/openshell/how-it-works/inference).
