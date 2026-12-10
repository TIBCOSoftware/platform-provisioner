# Running the Control Plane on an Oracle database you did not deploy

The oracle engine normally deploys an Oracle database **pod** into `tibco-ext` and points the Control
Plane at it. That is the cheapest option and the one the pipelines default to.

This page covers the other case: you need the Control Plane on Oracle, but an Oracle **container** is
not available to you. Typical reasons are a site policy against running Oracle in a container, a
licence that does not cover it, a DBA-managed instance you must use instead, or a performance run that
has to measure the platform against a database sized and tuned independently of the cluster.

The Control Plane does not care which of the two it is talking to. Every Oracle connection detail is
an input, and the in-cluster service name is only a default.

## What you need before you start

An Oracle 19c or 23ai instance the cluster can reach on its listener port, and on it:

- A pluggable database (PDB). Note its **real** name — you will need it, and it will usually not be
  the `ORCLPDB1` / `FREEPDB1` that the container images create.
- An account the Control Plane connects as. The pipelines use `system` by default; any account with
  equivalent rights to create and migrate the platform schema works.
- Network reachability from the cluster to the database, and from the database back if your site
  requires it. The in-cluster path never leaves the cluster, so this is new exposure to confirm.

The Control Plane still needs PostgreSQL in the cluster. Keycloak and langfuse stay on PostgreSQL on
both engine arms, so leave the PostgreSQL install enabled even when the Control Plane itself is on
Oracle. This is not a workaround; it is how the oracle arm is designed.

## Setting it up

Two recipes are involved. The infrastructure recipe decides whether an Oracle **pod** is deployed; the
Control Plane recipe decides what the Control Plane **connects to**. For an external database you want
the second without the first.

### 1. Do not deploy the Oracle pod

In the infrastructure recipe (`01-tp-on-prem.yaml` when generated, `tp-base-on-prem.yaml` in the
chart), leave the DB engine on `postgres`:

```yaml
meta:
  guiEnv:
    GUI_TP_DB_ENGINE: "postgres"
    GUI_TP_INSTALL_POSTGRES: "true"
```

`postgres` here means "deploy the PostgreSQL pod and no Oracle pod". It does not constrain what the
Control Plane uses — that is the next step. You need the PostgreSQL pod regardless, for Keycloak.

### 2. Point the Control Plane at your database

In the Control Plane recipe (`02-tp-cp-on-prem.yaml` when generated,
`pp-deploy-cp-core-on-prem.yaml` in the chart):

```yaml
meta:
  guiEnv:
    GUI_CP_DB_ENGINE: "oracle"
    GUI_CP_ORACLE_VERSION: "19c"              # must match the real instance
    GUI_CP_ORACLE_DB_HOST: "oracle.example.internal"
    GUI_CP_ORACLE_DB_PORT: "1521"
    GUI_CP_ORACLE_DB_NAME: "YOURPDB"          # the real PDB name, see below
    GUI_CP_ORACLE_DB_USER_NAME: "system"
    GUI_CP_ORACLE_DB_PASSWORD: "<password>"
```

`GUI_CP_ORACLE_DB_NAME` is the one that catches people out. Left empty it is derived from the Oracle
version, giving `ORCLPDB1` for 19c and `FREEPDB1` for 23ai — the names the container images create.
An external instance almost never uses those, so set it explicitly to the PDB you actually have.

A preTask validates the combination before anything is installed. It refuses a PDB name that belongs
to the *other* version — that pairing is always a mistake — and warns when an explicit name differs
from the version's default, because that is exactly the legitimate case here. Read the warning and
move on; it is telling you it noticed, not that you are wrong.

If you are driving this through the automation scripts rather than editing recipes by hand, note that
the Control Plane keys are normally derived from the infrastructure ones, so the two cannot diverge.
Setting `GUI_CP_*` by hand only takes effect on the recipe you actually run. Edit the generated
`02-tp-cp-on-prem.yaml` directly, after generation and before the run.

## Things to check before a performance run

**Service aliases and restarts.** Each Control Plane service connects through its own service alias
derived from the instance id. Oracle keeps an alias definition across a database restart but does not
necessarily start it again, and a defined-but-stopped alias answers with `ORA-12514`. On a container
that is a rare event; on a managed instance with maintenance windows, patching or failover it is not.
Confirm with your DBA that the aliases come back started after a restart, and agree how they are
restarted if not — before the run, not during it. A managed service may not grant the privileges the
usual remedies need.

**The Control Plane chart must support the engine at all.** The Oracle engine selector is only
understood by newer `tibco-cp-base` builds; the version the on-prem recipe defaults to does not read
it. Check the version you are deploying actually supports a database engine selector, and override it
if not.

**A JDBC driver is required on the oracle arm.** Identity management does not ship an Oracle driver,
and the chart does not supply a default one, so the Helm render fails without it. Supply it as either
an image or a PersistentVolumeClaim holding the jars:

- In the Control Plane recipe (or the UI), set `GUI_CP_JDBC_DRIVER_IMAGE_NAME` **and**
  `GUI_CP_JDBC_DRIVER_IMAGE_TAG`, or `GUI_CP_JDBC_DRIVER_PVC_CLAIM`.
- Through the automation scripts (`adjust-recipe.sh`, or the headless `tp-install-on-prem.sh`), export
  `GUI_TP_JDBC_DRIVER_IMAGE_NAME`, `GUI_TP_JDBC_DRIVER_IMAGE_TAG` or `GUI_TP_JDBC_DRIVER_PVC_CLAIM`
  instead. They are written into the generated `02-tp-cp-on-prem.yaml` as the matching `GUI_CP_*` keys.
  Only the ones you set are written; exporting a `GUI_CP_JDBC_DRIVER_*` key yourself has no effect.

All three keys default to empty in the recipe, so a run that names no driver is refused by a preTask
before anything is installed, with an error naming what to set, rather than failing later in the Helm
render. The check applies only on `oracle` and only when `tibco-cp-base` is installed; a run that skips
that release needs no driver. When both a claim and an image are set, the PVC wins.

The image is pulled from the Control Plane container registry with its pull secret; it must carry the
jars under `/drivers/` and is mounted at `/ext-driver`. It uses a Kubernetes image volume, so it needs
Kubernetes 1.35 or newer, or the `ImageVolume` feature gate enabled. The PVC is mounted read-only at
`/ext-driver/drivers` and works on any version, which usually makes it the right choice for an
existing cluster.

A driver alone is not enough: the run also needs an Oracle-capable `tibco-cp-base` (and MCP Hub, if
you install it). The recipe defaults to 1.21.0, which has no Oracle support, so override
`GUI_CP_PLATFORM_TIBCO_CP_BASE_VERSION` (and `GUI_CP_PLATFORM_MCP_HUB_VERSION`) to a version that does.

**TLS (`verify-full`).** To connect over TCPS, set `GUI_CP_ORACLE_DB_PORT` to the TCPS listener port
(usually 2484) and `GUI_CP_DB_SSL_MODE: "verify-full"`; `disable` and `verify-full` are the only modes
the MCP Hub takes on Oracle. The listener's certificate must name the host the Control Plane is given
(`GUI_CP_ORACLE_DB_HOST`), with a CN of 64 characters or fewer: the Oracle client refuses a longer one
with `ORA-29002`. The CA goes in a Secret in the Control Plane namespace, `db-ssl-root-cert` with the key
`db_ssl_root.cert` unless `GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME` / `GUI_CP_DB_SSL_ROOT_CERT_FILENAME` name
another, and you create it yourself before the run; the recipe does not (`GUI_CP_DB_SSL_ROOT_CERT` is
not read):

```bash
kubectl create secret generic db-ssl-root-cert -n <cp-namespace> --from-file=db_ssl_root.cert=ca.pem
```

An MCP Hub on `verify-full` also needs a `tibco-cp-mcp-hub` chart with Oracle TLS support, a 1.23.0
feature alpha set with `GUI_CP_PLATFORM_MCP_HUB_VERSION`; older Hub charts fail their db-setup hook. The
preTask notes this rather than refusing, since it cannot tell which chart it gets.

**Sizing is now yours.** The in-cluster pod ships with deliberate memory and shared-memory settings
because it shares a node with everything else. An external instance has none of that context, so size
it against your own workload rather than copying the pod's numbers.

## Checking it worked

Confirm the Control Plane is talking to your database rather than a pod:

```bash
# there should be no oracle pod in the cluster
kubectl get pods -n tibco-ext

# the control plane should be pointed at your host
kubectl get deploy -n <cp-namespace> -o yaml | grep -i -A2 'db_host\|DB_HOST'
```

Then query the database itself. A working Control Plane has rows in `oauth2_access_tokens`,
`oauth2_clients` and `defaultidpuser.data`. Do not gate on `IDP_DETAILS` or `KEYSTORES` being
populated — they are legitimately empty on a healthy installation, and `idm_tenants` does not exist at
all.
