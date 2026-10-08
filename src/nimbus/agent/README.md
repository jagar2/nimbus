# Simulator-only agent interface

This first milestone exercises the agent boundary **without connecting to a
microscope**. It is not a hardware safety certification. The existing
companion and vendor RPC surfaces are not reused or exposed.

## Install and start on the trusted control PC

This milestone supports a macOS/Linux operator terminal. Windows operator
approval and real hardware support are deliberately deferred.

```bash
conda activate nimbus
pip install -e ".[dev,mcp]"
```

Create a private credentials file **outside the repository**. Each agent gets
a separate token generated with `secrets.token_urlsafe(32)`, never a sample
token copied from documentation. Example structure (replace the placeholders):

```json
{
  "agents": [
    {
      "name": "planner",
      "token": "<unique randomly generated token of at least 32 characters>",
      "permissions": ["read", "acquire", "workflow"]
    },
    {
      "name": "observer",
      "token": "<a different randomly generated token>",
      "permissions": ["read"]
    }
  ]
}
```

Agent names use ASCII letters, digits, `_` or `-`; `operator` is reserved.
Tokens must be URL-safe strings of 32-256 characters. Malformed credential
errors omit input values to keep tokens out of diagnostic logs.

```bash
chmod 600 /private/path/nimbus-agents.json
nimbus agent-simulator --credentials /private/path/nimbus-agents.json \
    --directory /private/path/new-simulator-session
```

The session directory must not exist. Audit and synthetic artifacts are placed
there, under directory permissions `0700`. Run in a local interactive terminal;
unattended startup is refused. Exit the operator console with `quit` or EOF to
stop the server. Do not pipe LLM output into the operator terminal.

Point each MCP client at `http://127.0.0.1:8765/mcp`, using Streamable HTTP and
`Authorization: Bearer <that agent's token>`. These are pre-provisioned local
bearer credentials, not an OAuth issuance/login service. Clients must support
supplying this header. The service is loopback-only, rejects foreign Host and
Origin headers and does not offer a remote binding option. Do not forward the
port. Restart with new credentials to revoke a token.

Bearer permissions are a transport boundary, not an OS sandbox. A process with
arbitrary code execution under the operator's account may read its files or
interfere with its terminal. Keep agents away from the credentials file,
operator terminal and instrument network; hardware deployment will require
appropriate account/process isolation as well as these policy checks.

**One server process per simulator session.** All agent connections share its
one coordinator and client. Do not start a separate server for every agent:
separate processes have separate simulators and budgets, not shared ownership.
Future adapters must use the same coordinator, not construct instrument clients.

For a small, provider-swappable MCP client application, see
[the model application guide](../agent_app/README.md). It uses this interface
unchanged, defaults to read-only tools and has no operator approval authority.

## Small tool surface

| Tool | Permission | Behavior |
|---|---|---|
| `get_state` | `read` | Fresh scalar simulated state and remaining budget |
| `acquire_single_frame` | `acquire` | Create a pending single-frame request |
| `list_approved_workflows` | `read` | List fixed workflow IDs and effects |
| `request_workflow` | `workflow` | Create a pending `single_frame` or two-frame `preview_pair` |
| `get_action_status` | `read` | Read only that agent's action |
| `cancel_action` | `read` | Cancel only that agent's unstarted action |

Every agent requires `read` permission. Identity comes from the verified bearer
token, never from tool arguments. There is no approval, takeover, arbitrary
workflow, Python, stage, optics or vendor-call tool.

Frame requests use a single strict `parameters` object:

```json
{
  "parameters": {
    "sample_id": "fkf-au-20261008-01",
    "size": 128,
    "dwell_s": 0.000001
  }
}
```

Shapes are square with sides 64, 128 or 256. Dwell is finite and between
`1e-7` and `1e-5` seconds. Unknown fields, wrong types and invalid sample IDs
are rejected. A workflow additionally supplies its fixed `workflow` ID.
Tools return structured status with `simulation: true`; acquisition requests
return `pending`, **not a successful acquisition**.

## Operator approval and deterministic controls

1. Run `pending` in the local operator console.
2. Run `approve <action_id>`. The console displays the exact normalized request.
3. Type its full ID again to confirm.
4. The agent polls `get_action_status`; successful completion returns synthetic
   `.npy` artifact URIs, never full arrays in the model context.

Approval is bound to the immutable principal, parameters, workflow and ownership
epoch. It expires 60 seconds after request creation and is consumed once.
`invalidate` advances the ownership epoch and rejects all pending actions.
Capability and prepared-state checks run immediately before execution.
Whole workflows execute on one client thread without interleaving.

The shared session permits at most 20 frames and 5 seconds of **simulated scan
time** (`size * size * dwell_s`, summed across agents). These are not measured
dose limits or wall-clock deadlines. The full workflow budget is charged before
execution and is not refunded after failure. Up to 32 requests can be pending;
256 action records per session bound memory. An operator intentionally starting
a new session creates fresh simulator budgets.

The beam is simulated; cleanup commands blanking and verifies the mock's
read-back. Unconfirmed cleanup or audit failure disables new actions. Never
automatically retry a failed/uncertain physical action in a future hardware
adapter. Cancellation is only for unstarted work, not an emergency stop.

Audit decisions and outcomes are appended to `audit.jsonl`, flushed and fsynced.
Agent tokens are not written there. The journal is durable but **not
tamper-proof against the local operator**. Protocol/authentication/schema
rejections are reported through MCP/transport errors and server logs; the
coordinator journal records accepted requests and policy/execution decisions.
After interruption, an `execution_started` without a terminal outcome is
uncertain; the service does not resume or retry it. An artifact alone is not
proof of workflow completion. Synthetic arrays are not archived as NXem.

## Verification and next boundary

```bash
python -m pytest -q tests/test_agent_control.py tests/test_agent_mcp.py \
    tests/test_agent_cli.py tests/test_cli.py
```

Core tests need no MCP SDK; transport tests skip without the optional extra.
The CLI integration test starts a temporary loopback service, verifies it is
responsive, initializes a real MCP client, confirms an action through a local
terminal and stops the service.
They cover authentication, permissions, strict schemas, approval replay and
expiry, stale ownership/prepared state, fail-closed capabilities, cumulative
budgets, cross-agent isolation, workflow serialization, cleanup and audit faults.

Before hardware support, add site-approved workflows and policies, instrument
ownership leases/fencing, independent operator authentication, preparation
fingerprints, verified hardware blanking, calibrated exposure accounting, safe
artifact access and isolation from all alternative instrument-control routes.
Do not substitute the simulator's checks for hardware interlocks.
