{{/*
Resource names follow the release name, as they did with the sub-charts this
chart used before 1.0.0: <release>-postgresql and <release>-redis-master.
*/}}
{{- define "datastore.postgresql.fullname" -}}
{{- printf "%s-postgresql" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "datastore.valkey.fullname" -}}
{{- printf "%s-valkey" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Service name Nected's values already point at. */}}
{{- define "datastore.valkey.serviceName" -}}
{{- printf "%s-redis-master" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "datastore.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Usage: include "datastore.selectorLabels" (dict "component" "postgresql" "context" $) */}}
{{- define "datastore.selectorLabels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .context.Release.Name }}
{{- end -}}

{{- define "datastore.labels" -}}
helm.sh/chart: {{ include "datastore.chart" .context }}
{{ include "datastore.selectorLabels" . }}
app.kubernetes.io/part-of: datastore
app.kubernetes.io/managed-by: {{ .context.Release.Service }}
{{- end -}}

{{- define "datastore.postgresql.secretName" -}}
{{- .Values.postgresql.auth.existingSecret | default (include "datastore.postgresql.fullname" .) -}}
{{- end -}}

{{- define "datastore.valkey.secretName" -}}
{{- .Values.valkey.auth.existingSecret | default (include "datastore.valkey.fullname" .) -}}
{{- end -}}
