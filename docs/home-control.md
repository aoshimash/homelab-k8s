# home-control - Home Appliance Control Server

[home-control](https://github.com/aoshimash/home-control) operates home appliances
through SwitchBot. The Pebble app sends what is said on the ring's home gesture to
its webhook, and it runs the command at once by fixed rules; it is also an MCP
server. It was called index-gateway until home-control ADR 0018. Its design and
the reasons behind it are in that repository (`docs/adr/`).

## Current Configuration

| Item | Value |
|------|-------|
| Manifests | `k8s/apps/home-control/`, database in `k8s/configs/postgres/` |
| Image | `ghcr.io/aoshimash/home-control`, pinned `tag@sha256` in `deployment.yaml`. Private for now, pulled with the `ghcr-pull` Secret |
| URLs | `https://home-control.<tailnet>.ts.net/webhook/index` and `/mcp`, tailnet only |
| Tailnet identity | Standalone Tailscale operator proxy tagged `tag:k8s-home-control` (not the shared ProxyGroup) |
| Who can connect | Only the user's iPhone: the tailnet policy grants `tag:k8s-home-control` to the iPhone alone, and the gateway also requires the bearer token and checks `X-Forwarded-For` against `ALLOWED_IPS` |
| State | Database `index_gateway` on `postgres-cluster` (last air conditioner settings; kept under its old name) |
| Device names | ConfigMap `home-control-devices` (not secret) |
| Notifications | ntfy.sh, topic in the Secret |
| Automation API | Port 8081, `POST /automation/command`, in-cluster only, for Home Assistant (home-control ADR 0020; see `docs/home-assistant.md`). Token in Secret `home-control-automation` |
| Pod user | 1000 (the image's `node` user), read-only root filesystem |

The Pebble app calls the MCP server from the iPhone itself, not from Pebble's
cloud (only the language model runs in the cloud), so the endpoint does not
need to be on the internet. The iPhone must be connected to the tailnet; turn on
on-demand connection in the Tailscale iOS app. When it is not connected, calls
fail in the Pebble app and the gateway never sees them.

## Tailnet Policy

The tailnet policy is managed by GitOps in the private repository
`homelab-k8s-private` (`tailscale/policy.hujson`); edits in the admin console are
locked. The entries home-control needs are below. `100.64.0.10` stands for the
iPhone's tailnet IP.

```jsonc
{
  "hosts": {
    // The iPhone, by IP: tagging a personal device would drop its user identity.
    "index-iphone": "100.64.0.10"
  },
  "tagOwners": {
    // The operator creates the proxy device with this tag.
    "tag:k8s-home-control": ["tag:k8s-operator"]
  },
  "grants": [
    { "src": ["index-iphone"], "dst": ["tag:k8s-home-control"], "ip": ["tcp:443"] }
  ]
}
```

Grants only add access; there is no deny rule. The policy has no allow-all rule,
so only the iPhone reaches the proxy. Check that a device other than the iPhone
cannot reach `https://home-control.<tailnet>.ts.net/healthz`.

The `tagOwners` entry has to exist before Flux applies the Ingress, or the
operator cannot create the proxy.

## Secrets

Four SOPS-encrypted Secrets. Create them with the age key at the repository
root (`SOPS_AGE_KEY_FILE=age.agekey`).

### Database role: `k8s/configs/postgres/secret-index-gateway-db.sops.yaml`

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-index-gateway-user
  namespace: postgres
  labels:
    cnpg.io/reload: "true"
type: kubernetes.io/basic-auth
stringData:
  username: index_gateway
  password: <random, e.g. openssl rand -hex 24>
```

### App settings: `k8s/apps/home-control/app/secret-home-control.sops.yaml`

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: home-control
  namespace: home-control
type: Opaque
stringData:
  # Also entered in the Pebble app as "Bearer <token>". openssl rand -hex 32
  AUTH_TOKEN: <random>
  # The iPhone's tailnet IP (Tailscale admin console > Machines).
  ALLOWED_IPS: <iPhone tailnet IP>
  SWITCHBOT_TOKEN: <SwitchBot app > Profile > Preferences > Developer Options>
  SWITCHBOT_SECRET: <same place>
  # Anyone who knows the topic can read it. openssl rand -hex 16
  NTFY_TOPIC: <random>
  DATABASE_URL: postgres://index_gateway:<password above>@postgres-cluster-rw.postgres.svc:5432/index_gateway
```

### Automation token: `k8s/apps/home-control/app/secret-home-control-automation.sops.yaml`

`AUTOMATION_TOKEN` (`openssl rand -hex 32`). Home Assistant sends the same token
from `k8s/apps/home-assistant/app/secret-home-control-token.sops.yaml` as
`HOME_CONTROL_AUTHORIZATION: Bearer <token>`. Rotate both together.

### Image pull: `k8s/apps/home-control/app/secret-ghcr-pull.sops.yaml`

Needed until the image is public. Use a fine-grained or classic token with only
`read:packages`.

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: ghcr-pull
  namespace: home-control
type: kubernetes.io/dockerconfigjson
stringData:
  .dockerconfigjson: |
    {"auths":{"ghcr.io":{"auth":"<base64 of aoshimash:TOKEN>"}}}
```

When the image is made public, delete this Secret and the `imagePullSecrets`
entry.

## Device IDs

The ConfigMap ships with `REPLACE-...` placeholders. List the account's devices
(infrared remotes are under `infraredRemoteList`):

```bash
t=$(($(date +%s) * 1000)); nonce=$(uuidgen)
sign=$(printf '%s' "${SWITCHBOT_TOKEN}${t}${nonce}" \
  | openssl dgst -sha256 -hmac "$SWITCHBOT_SECRET" -binary | base64)
curl -s https://api.switch-bot.com/v1.1/devices \
  -H "Authorization: $SWITCHBOT_TOKEN" -H "sign: $sign" -H "t: $t" -H "nonce: $nonce" | jq
```

At startup the gateway logs a warning for every configured ID the account does
not have, and the vacuum's command set is chosen from its reported device type.

## Pebble App Setup

Home commands (home-control ADR 0017): set **Double click & hold** to "Webhook only"
and give it the Index webhook:

- URL: `https://home-control.<tailnet>.ts.net/webhook/index`
- Payload: transcription (audio is not used)
- Header: `Authorization: Bearer <AUTH_TOKEN>`

On that gesture (`X-Index-Trigger: double-click-hold`, set by `WEBHOOK_EXECUTE_TRIGGERS`)
the server reads the words as a home command by fixed rules, runs it at once, and sends
nothing more on success (the Pebble app's own notice shows what was heard, ADR 0019). When the words are not understood or the command fails it answers 422, so the Pebble app shows a failure, and sends the reason by ntfy. On any other gesture
with "Also send to webhook" it only sends a "heard you" notification (ADR 0015).
Hold & Talk goes to the ChatGPT agent plugin (ADR 0016).

MCP clients on the tailnet can use `https://home-control.<tailnet>.ts.net/mcp`
(Streamable HTTP, `Authorization: Bearer <AUTH_TOKEN>`).

## Checks

```bash
kubectl -n home-control get pods
kubectl -n home-control logs deploy/home-control   # JSON lines
```

A failed SwitchBot call sends a ntfy notification (at most one per cause every
10 minutes).
