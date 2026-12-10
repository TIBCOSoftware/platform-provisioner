## Prepare EKS

### Verify if we can access the AWS account

Under the project root; run the following command to test the pipeline and aws role. Use your own AWS account and AWS profile.
You need to make sure that you have login to your AWS account. The platform provisioner script will create a docker container to run the pipeline scripts with the given recipe.
It will mount `"${HOME}"/.aws` folder to the docker container to access the AWS profile.

```bash
export ACCOUNT=""
export AWS_PROFILE=""
export PIPELINE_INPUT_RECIPE="tests/e2e/test-aws.yaml"

./dev/platform-provisioner.sh
```

### Create EKS cluster

After making sure that the pipeline can access the AWS account, we can now use deploy-tp-eks.yaml recipe to create a new EKS for TIBCO Platform.

```bash
export ACCOUNT=""
export AWS_PROFILE=""
export PIPELINE_INPUT_RECIPE="docs/recipes/k8s/cloud/deploy-tp-eks.yaml"

./dev/platform-provisioner.sh
```

We now have a new EKS to be ready to deploy TIBCO Platform.

Environment variables that need to set in the recipe:
```yaml
meta:
  globalEnvVariable:
    PIPELINE_AWS_MANAGED_ACCOUNT_ROLE: "" #AWS Role which needs to be assumed
    TP_CLUSTER_NAME: ""
    TP_DOMAIN: ""
```

## Database engine: PostgreSQL or Oracle

The `deploy-tp-eks.yaml` recipe installs the infrastructure tier database. By default it installs PostgreSQL.
Setting the DB engine to `oracle` additionally installs an Oracle database as a separate release of the same
`on-premises-third-party` chart. PostgreSQL keeps its own install toggle and is still installed either way,
because the other services on this cluster need it whatever engine the Control Plane uses.

Environment variables that need to set in the recipe:
```yaml
meta:
  globalEnvVariable:
    TP_DB_ENGINE: "oracle" # postgres | oracle
    TP_ORACLE_VERSION: "19c" # 19c | 23ai
    TP_ORACLE_PASSWORD: ""
```

### Oracle needs the private chart repository

The public chart repository publishes `on-premises-third-party` **without** the `oracledb` subchart. Pointing the
oracle engine at the public repo resolves the chart perfectly well and installs no database at all. Use the private
JFrog repository, which needs a token:

```yaml
meta:
  globalEnvVariable:
    TP_CHART_REPO: "https://csgprdusw2reposaas.jfrog.io/artifactory/api/helm/tibco-platform-helm-dev-github"
    TP_CHART_REPO_USER_NAME: ""
    TP_CHART_REPO_TOKEN: ""
```

A preTask checks this before the cluster is built — that the chart resolves, that it declares the `oracledb`
subchart, and that it understands the version selector — and refuses the run, rather than letting the pipeline
finish successfully with no Oracle pod.

`TP_CHART_REPO` is shared by every release that resolves a **TIBCO** chart, not just the Oracle one. Repointing it
moves all of them onto the private repository, which serves branch builds rather than the public stable channel:

| Follows `TP_CHART_REPO` | Unaffected (their own upstream URLs) |
|---|---|
| `dp-config-aws` (eight releases), `dp-config-es`, `on-premises-third-party` | `cert-manager`, `external-dns`, `metrics-server`, `eck-operator`, `kube-prometheus-stack`, `aws-load-balancer-controller` |

So selecting Oracle changes the source of the TIBCO charts, including the PostgreSQL release, which otherwise
resolves `^1.0.0` against the public channel. That is the existing behaviour of this recipe and of the on-prem
recipes; it is called out here only so the change of source is a decision rather than a surprise. There is no
per-release override — a chart's repository is its `repo.helm.url`, and pinning a version does not keep it on the
public channel. If you need the TIBCO charts split across both, run the Oracle release separately against the
private repo.

### The Oracle chart version is a literal pin

`TP_ORACLE_CHART_VERSION` is a literal version, not a caret range like the other charts in this recipe. The version
presets the oracle arm depends on ship in a **prerelease** build of `on-premises-third-party`, and a caret range
cannot resolve a prerelease: `^1.0.0` quietly selects an older release instead, which takes `database.version` as an
unknown key and drops it. Take the pin from the recipe's own default; do not replace it with a range.

### 19c and 23ai are coherent sets, not independent knobs

`database.version` is the single knob. It selects one preset: the image registry, repository, tag and lineage, the
SID and PDB that image creates on first boot, the health command the image actually ships, the first-boot budget and
the default memory, shm and disk sizes — all together. The recipe derives `TP_ORACLE_SID` and `TP_ORACLE_PDB` from the
version and sends them only as assertions; the chart compares them against its own preset and fails the render if they
name a different version's database. No image coordinates are sent from the recipe at all.

| | 19c | 23ai |
|---|---|---|
| SID / PDB | `ORCLCDB` / `ORCLPDB1` | `FREE` / `FREEPDB1` |
| image | `docker.io`, cannot be mirrored | TIBCO registry, mirrored |
| first boot | runs `dbca` to create a CDB+PDB, around 18 minutes; 3600s startup budget | opens a pre-created database; 900s startup budget |
| volume | 25Gi | 12Gi |

The Oracle release is given `timeout: 2h`, longer than every other release here. Helm's clock starts at
`helm upgrade --install`, before the image pull and the scheduling, so a 1h timeout is strictly tighter than the
budget the chart itself considers acceptable and would abort a database that is still legitimately initialising.

#### In UI mode, raise the pipeline budget before selecting 19c

That 2h is a ceiling on the Oracle release alone. When this recipe runs through the provisioner UI it runs as a
single Tekton task, and that task has its own budget — `taskRunTimeout: 1h55m0s` inside `pipelineRunTimeout: 2h`
(`charts/helm-install/values.yaml`). The budget covers the **whole** recipe: creating the EKS cluster, EFS, storage,
cert-manager, external-dns, metrics-server, ingress and PostgreSQL all run before Helm reaches Oracle. Cluster
creation alone is typically around twenty minutes.

So on 19c, whose first boot runs `dbca` for around eighteen minutes on top of a 2.9GB pull, the task budget — not
the release timeout — is what will cut the run short, and the failure surfaces as a cancelled task rather than a
Helm timeout. Raise `taskRunTimeout` and `pipelineRunTimeout` for the pipeline before running 19c on EKS, or select
23ai, which opens a pre-created database in about two minutes from a mirrored image. Running the recipe headlessly
is not affected; the Tekton budget applies to UI mode only.

### Choosing the Oracle version is install-time only

The selected version also fixes `persistenceSize`, which renders into `volumeClaimTemplates` — an **immutable**
StatefulSet field. Changing the version on an existing release is rejected by the API server before the new image can
ever roll. The volume would hold the previous version's datafiles in any case, which no Oracle release opens in place.
Switching versions means a **new release** (new PVC) plus a data migration: export from the old database, import into
the new one. Decide the version before the first install.

### Plan the 19c image pull on EKS

The 19c image is OTN-licensed: it cannot be mirrored into the TIBCO registry, so it is pulled anonymously from
`docker.io` and is about 2.9 GB. `create-eks.sh` sets `privateNetworking: true` on the node group, so every node
egresses through **one shared NAT gateway address**, and Docker Hub rate-limits anonymous pulls per source IP. On a
multi-node EKS cluster that single IP is shared by every node and by anything else pulling anonymously from the same
account. This is a real risk here that does not exist on single-node k3s, and it surfaces as a mid-run
`ImagePullBackOff` with `toomanyrequests` after the cluster has already been built.

Handle it before the run, not during it:

* **Pre-pull.** Pull the 19c image onto the nodes ahead of the Helm release (for example with a short-lived DaemonSet),
  so the Oracle pod starts from a warm cache wherever it lands.
* **Mirror it.** If the account has a pull-through cache or an ECR mirror, mirror the image there and point the chart
  at it with `oracledb.image.registry` (which always wins over the preset's pin), or with `oracledb.image.repository`
  plus the global container registry URL.

23ai is mirrored into the TIBCO registry and follows `global.tibco.containerRegistry.url` like every other umbrella
image, so it is not affected.

### Node sizing

The Oracle memory sizes come from the chart's version preset, not from this recipe. For 19c that is a 10Gi memory
request and a 16Gi limit, and the preset creates the database with SGA and PGA caps that fit inside that limit. Do not
override `oracledb.resources` here: a different limit without matching caps either wastes the headroom or lets the
database outgrow the container.

Kubernetes schedules on **requests**, not limits. A 10Gi request leaves little room on the default `m5a.xlarge`
(16 GiB, roughly 14.3 GiB allocatable), which is shared with the rest of the stack, so a larger node type is
recommended — `m5a.2xlarge` or `m5.2xlarge` via `TP_CLUSTER_INSTANCE_TYPE`.

### This installs the infrastructure tier only

The oracle engine installs the **database**, nothing else. A Control Plane running on Oracle additionally needs an
Oracle-capable `tibco-cp-base` (1.21.0 has no database engine selector at all) and a JDBC driver, and neither this
EKS recipe nor `tp-cp.yaml` supplies either: `tp-cp.yaml` still deploys against PostgreSQL. Running the oracle engine
here gives you an Oracle database on the cluster; it does not give you a Control Plane on Oracle. The on-prem Control
Plane recipe does take a JDBC driver; see
[Running the Control Plane on an Oracle database you did not deploy](../on-prem/oracle-external-database.md).

## Deploy TIBCO Control Plane on EKS

Make sure that your kubeconfig can connect to the target EKS cluster. Then we can install CP on EKS with the following command:

```bash
export ACCOUNT=""
export AWS_PROFILE=""
export PIPELINE_INPUT_RECIPE="docs/recipes/controlplane/tp-cp.yaml"

./dev/platform-provisioner.sh
```

By default; maildev will be installed. You can access maildev using: http://mail.<CP_DNS_DOMAIN>

Environment variables that need to set in the recipe:
```yaml
meta:
  globalEnvVariable:
    PIPELINE_AWS_MANAGED_ACCOUNT_ROLE: "" #AWS Role which needs to be assumed
    # container registry
    CP_CONTAINER_REGISTRY: "" # use jFrog for CP production deployment 
    CP_CONTAINER_REGISTRY_USERNAME: ""
    CP_CONTAINER_REGISTRY_PASSWORD: ""

    CP_CLUSTER_NAME: ""
    CP_DNS_DOMAIN: ""
    CP_STORAGE_CLASS: "" 

    CP_INGRESS_CLASSNAME: "nginx" 
    CP_SKIP_BOOTSTRAP_INGRESS: true #This bootstrap ingress is needed in case of onprem minikube etc, needs to be skipped for aws
```
