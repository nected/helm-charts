{{- /*
NECTED CUSTOMIZATION (not in upstream temporalio/helm-charts).

Refuses to render when the values still use the nected/temporal 0.54.x layout,
listing every legacy key in one message and offering two ways out: convert the
values with the script shipped in this chart (scripts/migrate-values.py), or
stay on chart 0.54.2 with the existing values file.

Why our own guard instead of upstream's validations:
  - upstream reports only the first legacy key it meets, with no way to fix it;
  - some moved keys are not checked upstream at all and would be ignored
    silently, e.g. server.config.numHistoryShards (falls back to 512 and the
    server refuses to start against a 256-shard database) and server.metrics.tags.

It is called from two places so it wins whatever order Helm renders in:
  - validations.yaml, before upstream's temporal.validateDeprecations
    (one-line patch to an upstream file: re-apply on every upstream bump);
  - zz-nected-legacy-values-guard.yaml, which Helm renders before the other
    top-level templates.

imagePullSecrets: {} is not checked here: Helm drops a map that replaces a
list default while merging values ("skipped value ... Not a table") before any
template runs. The converter script still rewrites it.
*/ -}}
{{- define "nected.legacyValuesGuard" -}}
{{- $v := .Values -}}
{{- $server := $v.server | default dict -}}
{{- $config := $server.config | default dict -}}
{{- $persistence := $config.persistence | default dict -}}
{{- $metrics := $server.metrics | default dict -}}
{{- $schema := $v.schema | default dict -}}
{{- $found := list -}}

{{- range $key := list "cassandra" "elasticsearch" "mysql" "postgresql" "prometheus" "grafana" -}}
  {{- if hasKey $v $key -}}
    {{- if eq $key "elasticsearch" -}}
      {{- $found = append $found "elasticsearch.*  ->  server.config.persistence.datastores.visibility.elasticsearch" -}}
    {{- else -}}
      {{- $found = append $found (printf "%s.*  ->  removed (bundled sub-chart no longer exists; deploy it with the datastore chart)" $key) -}}
    {{- end -}}
  {{- end -}}
{{- end -}}

{{- range $store := list "default" "visibility" -}}
  {{- if kindIs "map" (get $persistence $store) -}}
    {{- $found = append $found (printf "server.config.persistence.%s  ->  server.config.persistence.datastores.%s (sql.driver/host/port/database become pluginName/driverName/connectAddr/databaseName)" $store $store) -}}
  {{- end -}}
{{- end -}}
{{- if hasKey $persistence "additionalStores" -}}
  {{- $found = append $found "server.config.persistence.additionalStores  ->  server.config.persistence.datastores.<name>" -}}
{{- end -}}
{{- if hasKey $config "numHistoryShards" -}}
  {{- $found = append $found "server.config.numHistoryShards  ->  server.config.persistence.numHistoryShards (MUST keep the same value)" -}}
{{- end -}}
{{- if hasKey $config "prometheus" -}}
  {{- $found = append $found "server.config.prometheus  ->  server.config.metrics.prometheus" -}}
{{- end -}}
{{- range $key := list "tags" "excludeTags" -}}
  {{- if hasKey $metrics $key -}}
    {{- $found = append $found (printf "server.metrics.%s  ->  server.config.metrics.%s" $key $key) -}}
  {{- end -}}
{{- end -}}
{{- range $key := list "createDatabase" "setup" "update" -}}
  {{- if hasKey $schema $key -}}
    {{- $found = append $found (printf "schema.%s  ->  createDatabase / manageSchema on each datastore" $key) -}}
  {{- end -}}
{{- end -}}
{{- if hasKey $server "internalFrontend" -}}
  {{- $found = append $found "server.internalFrontend  ->  server.internal-frontend" -}}
{{- end -}}
{{- if hasKey $server "sidecarContainers" -}}
  {{- $found = append $found "server.sidecarContainers  ->  removed (use server.additionalInitContainers with restartPolicy: Always)" -}}
{{- end -}}

{{- if $found -}}
{{- $lines := list -}}
{{- range $found -}}{{- $lines = append $lines (printf "  - %s" .) -}}{{- end -}}
{{- fail (printf `

Temporal chart %s uses a new values layout, and the values you supplied are in the
old nected/temporal 0.54.x layout. Nothing has been changed in the cluster.

Legacy keys found:
%s

Choose one of the following.

Option 1: upgrade to %s (convert your values file once)

  helm pull nected/temporal --version %s --untar --untardir /tmp/temporal-chart
  python3 /tmp/temporal-chart/temporal/scripts/migrate-values.py temporal-values.yaml -o temporal-values.v1.yaml

  # dependency: PyYAML (pip install pyyaml), or run it with: uv run <script> ...
  # --check reports legacy keys without writing anything.

  Review temporal-values.v1.yaml (comments and YAML anchors are not kept), then:

  helm upgrade temporal nected/temporal --version %s -n <namespace> -f temporal-values.v1.yaml

Option 2: stay on 0.54.2 with your existing values file (no conversion needed)

  helm upgrade temporal nected/temporal --version 0.54.2 -n <namespace> -f temporal-values.yaml
` .Chart.Version (join "\n" $lines) .Chart.Version .Chart.Version .Chart.Version) -}}
{{- end -}}
{{- end -}}
