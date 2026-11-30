{{- define "authority.labels" -}}
app.kubernetes.io/part-of: eunomia
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
eunomia.upm.es/kind: authority
{{- end }}

{{- define "authority.selector" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/name: {{ .name }}
{{- end }}

{{- define "authority.heimdallImage" -}}
{{ .Values.image.heimdall.repository }}:{{ .Values.image.heimdall.tag | default .Chart.AppVersion }}
{{- end }}

{{- define "authority.fafnirImage" -}}
{{ .Values.image.fafnir.repository }}:{{ .Values.image.fafnir.tag }}
{{- end }}

{{- define "authority.routeHost" -}}
{{ .Values.route.hostname | default (printf "%s.%s" .Release.Name .Values.route.domain) }}
{{- end }}

{{/* The host peers dial: publicUrl.host, else the route's, else the Service. */}}
{{- define "authority.publicHost" -}}
{{- if .Values.publicUrl.host -}}{{ .Values.publicUrl.host }}
{{- else if .Values.route.enabled -}}{{ include "authority.routeHost" . }}
{{- else -}}heimdall.{{ .Release.Namespace }}.svc.cluster.local
{{- end -}}
{{- end }}

{{/* True (non-empty) when peers reach Heimdall through a proxy on the default port. */}}
{{- define "authority.behindProxy" -}}
{{- if and (not .Values.publicUrl.port) (or .Values.publicUrl.host .Values.route.enabled) }}true{{ end -}}
{{- end }}

{{- define "authority.publicUrl" -}}
{{ .Values.publicUrl.protocol }}://{{ include "authority.publicHost" . }}
{{- if .Values.publicUrl.port }}:{{ .Values.publicUrl.port }}{{ else if not (include "authority.behindProxy" .) }}:{{ .Values.httpPort }}{{ end }}
{{- end }}

{{/* authority.yaml: the repo template, pointed at this namespace's services. */}}
{{- define "authority.config" -}}
{{- $file := ternary "eco_authority.template.yaml" "dataspace_authority.template.yaml" (eq .Values.role "eco") -}}
{{- $port := toString .Values.httpPort -}}
{{- $cfg := .Files.Get (printf "files/config/%s" $file) | replace "${PORT}" $port | fromYaml -}}
{{- /* port: what peers dial (null = default of the protocol). internal_port: what
     Heimdall listens on when it differs, as in static/config/heimdall/prod. */ -}}
{{- $http := dict "protocol" .Values.publicUrl.protocol "url" (include "authority.publicHost" .) "port" $port "internal_port" nil -}}
{{- if .Values.publicUrl.port -}}
  {{- $public := toString .Values.publicUrl.port -}}
  {{- if ne $public $port }}{{ $_ := set $http "port" $public }}{{ $_ := set $http "internal_port" $port }}{{ end -}}
{{- else if include "authority.behindProxy" . -}}
  {{- $_ := set $http "port" nil }}{{ $_ := set $http "internal_port" $port -}}
{{- end -}}
{{- $_ := set $cfg "http_host" $http -}}
{{- $_ := set $cfg.hosts_config "http" $http -}}
{{- $_ := set $cfg.db_config "url" .Values.database.host -}}
{{- $_ := set $cfg.db_config "port" (toString .Values.database.port) -}}
{{- toYaml (mergeOverwrite $cfg .Values.config) -}}
{{- end }}

{{- define "authority.fafnirConfig" -}}
{{- $cfg := .Files.Get "files/config/fafnir.template.yaml" | fromYaml -}}
{{- $_ := set $cfg.db_config "url" .Values.database.host -}}
{{- $_ := set $cfg.db_config "port" (toString .Values.database.port) -}}
{{- toYaml $cfg -}}
{{- end }}

{{/* Waits until Postgres accepts connections (the compose `service_healthy`). */}}
{{- define "authority.waitForDb" -}}
- name: wait-db
  image: {{ .Values.database.image }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["sh", "-c", "until pg_isready -h {{ .Values.database.host }} -p {{ .Values.database.port }}; do sleep 2; done"]
{{- end }}
