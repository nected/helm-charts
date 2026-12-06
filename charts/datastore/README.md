# Nected Datastore
Helm chart that installs the data stores the Nected platform needs, for
environments that do not already have them:

| Store | Image | Service |
|---|---|---|
| PostgreSQL 17 | `postgres` (official) | `<release>-postgresql:5432` |
| Valkey 8, Redis compatible | `valkey/valkey` (official) | `<release>-redis-master:6379` |
| Elasticsearch 9 | `docker.elastic.co/elasticsearch/elasticsearch` | `elasticsearch-master:9200` |

With the release named `datastore`, these are the hostnames the sample Nected
and Temporal values already use.

## Install
```
helm repo add nected https://charts.nected.io
helm upgrade -i datastore nected/datastore -f datastore-values.yaml
```
Sample values: https://charts.nected.io/values/datastore-values.yaml

On Azure, the storage CSI drivers must be enabled on the cluster:
```
az aks update -n <Cluster Name> -g <Resource Group> --enable-disk-driver --enable-file-driver --enable-blob-driver --enable-snapshot-controller
```

## Notes
- The PostgreSQL user in `postgresql.auth` is created on first start and is the
  superuser of the instance. Changing the values later does not change an
  existing database.
- Valkey runs without persistence and without a password by default.
- Elasticsearch runs with security disabled: the password in
  `elasticsearch.secret.password` is accepted but not enforced.

## Upgrading from 0.1.x
Chart 0.1.x used the Bitnami PostgreSQL 16 and Redis charts and Elasticsearch
8.5. Chart 1.0.0 cannot upgrade that release in place, and `helm upgrade`
stops with a message if it finds it. The values layout also changed: see the
sample values above.

Do this in a maintenance window, with the Nected and Temporal services scaled
down. Replace `datastore` with your release name.

1. Back up PostgreSQL (all databases, including `temporal`). `<password>` is
   the old `postgresql.global.postgresql.auth.postgresPassword`:
```
kubectl exec datastore-postgresql-0 -- env PGPASSWORD=<password> pg_dumpall -U postgres > nected-backup.sql
```
2. To keep the Elasticsearch data (audit logs, Temporal visibility), move it to
   8.19 first; Elasticsearch 9 does not start on older data. Skip this step if
   that data can be dropped.
```
helm upgrade datastore nected/datastore --version 0.1.3 --reuse-values --set elasticsearch.imageTag=8.19.26
kubectl rollout status statefulset/elasticsearch-master
```
3. Uninstall the old release. The PostgreSQL volume is removed with it; the
   Elasticsearch volume is removed too unless you keep it as described below.
```
helm uninstall datastore
```
   To keep the Elasticsearch data, set
   `elasticsearch.persistence.persistentVolumeClaimRetentionPolicy.whenDeleted=Retain`
   in step 2, so its volume claim survives the uninstall and is picked up again.
4. Install chart 1.0.0 with the new values layout and restore. Three errors
   are expected and harmless: the `nected` role and the `nected` database
   already exist, and `permission denied to alter role`.
```
helm upgrade -i datastore nected/datastore -f datastore-values.yaml
kubectl rollout status statefulset/datastore-postgresql
kubectl exec -i datastore-postgresql-0 -- psql -U nected -d nected -q < nected-backup.sql
```
5. Start Temporal and Nected again.

Valkey holds cache data only, so there is nothing to migrate.

### If PostgreSQL uses your own volume claim
If the old release used `postgresql.primary.persistence.existingClaim`, set
`postgresql.persistence.existingClaim` to the same claim (chart 1.0.1 and
later). The claim is not removed by the uninstall in step 3. PostgreSQL 17
starts empty in a new `pgdata` directory on that volume and you restore the
backup as in step 4; the old PostgreSQL 16 files stay untouched next to it in
the `data` directory, and can be deleted once the restore is verified.

If the PostgreSQL pod then fails with
`mkdir: cannot create directory '/var/lib/postgresql/data/pgdata': Permission denied`,
the cluster is not applying `fsGroup` to that volume (typical for a hand-made
PersistentVolume). Set `postgresql.persistence.fixPermissions: true` (chart
1.0.2 and later).
