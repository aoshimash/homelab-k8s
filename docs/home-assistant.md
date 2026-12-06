# Home Assistant - Automation Engine

Home Assistant decides **when** something happens at home (time, sunset,
presence, device states) and asks home-control to **do** it. home-control drives
the appliances through SwitchBot; Home Assistant does not talk to SwitchBot
itself (home-control ADR 0013). The split is home-control ADR 0020.

## Current Configuration

| Item | Value |
|------|-------|
| Manifests | `k8s/apps/home-assistant/` |
| URL | `https://home-assistant.<tailnet>.ts.net` (tailnet only, ProxyGroup `ingress-proxies`) |
| `configuration.yaml` | ConfigMap `home-assistant-recorder-config` (`configmap-recorder.yaml`) |
| Automations | ConfigMap `home-assistant-automations` (`configmap.yaml`), mounted read-only as `automations.yaml` |
| Presence | Home Assistant Companion app on the phone; `zone.home` counts the people at home |
| Home location for `zone.near_home` | Secret `home-assistant-location` (`secret-location.sops.yaml`), env `HOME_LATITUDE` / `HOME_LONGITUDE` |
| Calls to home-control | `rest_command.home_control` → `http://home-control.home-control.svc.cluster.local:8081/automation/command` |
| Token | Secret `home-control-token` (`HOME_CONTROL_AUTHORIZATION`, `Bearer <token>`), same token as home-control's `home-control-automation` |
| State | Recorder in `postgres-cluster`; UI settings in `.storage` on the `home-assistant-config` volume (K8up backup) |

## What Is Code and What Is Not

In Git: `configuration.yaml`, automations, the `rest_command` to home-control.
Edit them here and let Flux apply them; the automation editor in the UI cannot
save, because `automations.yaml` is a read-only mount.

Not in Git, set once in the UI and kept in `.storage`:

- Onboarding: the owner account, and the home location (Settings > System >
  General). The home location defines `zone.home` and the sunset time. It is not
  written in this public repository on purpose.
- Linking the Companion app's device tracker to the person (Settings > People),
  so that the person counts toward `zone.home`.

## Adding an Automation

Add an entry to `automations.yaml` in `configmap.yaml`. To operate an appliance,
call `rest_command.home_control` with the words you would say on the Pebble home
gesture:

```yaml
- id: example
  alias: 例
  triggers:
    - trigger: sun
      event: sunset
  actions:
    - action: rest_command.home_control
      data:
        text: リビングの照明を暖色に
```

home-control reads the words by the same rules as the gesture (home-control ADR
0017). Words it does not understand, and failed commands, are answered with 422
and reported by ntfy. Try a phrase on the gesture first.

Reloader restarts Home Assistant when the ConfigMap changes.

## Current Automations

| ID | What |
|----|------|
| `warm_lights_at_sunset_when_home` | At sunset, if someone is home, リビングの照明を暖色に |
| `warm_lights_on_arrival_after_sunset` | When the first person comes home between sunset and midnight, リビングの照明を暖色に |
| `away_mode_on_leaving` | When nobody has been home for 3 minutes: turn `input_boolean.away_mode` on, then 電気を全部消して, エアコンを全部消して, 掃除機をかけて |
| `welcome_home_when_near` | While `away_mode` is on, when someone enters `zone.near_home` (or reaches home first): turn `away_mode` off, then 掃除機を戻して, リビングのエアコンをつけて, and リビングの照明をつけて (暖色に after dark) |

### Leaving and coming home

`zone.near_home` ("Near Home") is a 1 km zone around the home location, defined in
`configuration.yaml`. Its centre comes from the SOPS Secret `home-assistant-location`
(`HOME_LATITUDE`, `HOME_LONGITUDE`), so that the home location stays out of this public
repository. Three decimal places (about 100 m) are enough. The Companion app registers
every zone as a geofence, so entering it is reported even when the app is in the
background. Inside `zone.home` a person's state is `home` (the smaller zone wins), so
`zone.near_home` counts only people nearby who are not home yet. To change how early
the welcome runs, change `radius`.

`input_boolean.away_mode` makes the welcome run once per outing and never on the way
out: leaving passes through `zone.near_home` before `away_mode` is on. A short walk that
never leaves `zone.near_home` still ends the outing, through the `zone.home` trigger.

The air conditioner command gives no mode or temperature, so home-control resumes the
last settings it sent (heating in winter, cooling in summer).

The living room lights are infrared: their state is unknown, and the warm preset
(`tonePresets.warm` in home-control's devices ConfigMap) turns a light that is
off on. That is accepted for these automations.

## Companion App Setup (once per phone)

1. Install the Home Assistant Companion app. Keep the Tailscale app's on-demand
   connection on, so the phone reaches the tailnet URL.
2. Sign in at `https://home-assistant.<tailnet>.ts.net`.
3. Allow location access **Always** (and precise location). The app reports
   entering and leaving `zone.home` in the background.
4. In Settings > People, attach the phone's device tracker to your person.

Check: Developer tools > States shows `zone.home` as `1` at home and `0` away.

## Network

home-control's network policy admits Home Assistant pods (`app: home-assistant`
in `home-assistant`) to port 8081 only. Port 8080 (`/mcp`, `/webhook/index`)
stays reachable from the Tailscale proxies alone, because it trusts
`X-Forwarded-For`.

## Checks

```bash
kubectl -n home-assistant logs deploy/home-assistant | grep -i rest_command
kubectl -n home-control logs deploy/home-control | grep '"automation command"'
```
