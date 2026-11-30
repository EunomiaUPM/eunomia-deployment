{{- define "agent.labels" -}}
app.kubernetes.io/part-of: eunomia
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
eunomia.upm.es/kind: agent
{{- end }}

{{- define "agent.selector" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/name: {{ .name }}
{{- end }}

{{- define "agent.image" -}}
{{ .Values.image.agent.repository }}:{{ .Values.image.agent.tag | default .Chart.AppVersion }}
{{- end }}

{{- define "agent.dataplaneImage" -}}
{{- with .Values.dataplane.image.repository -}}
{{ . }}:{{ $.Values.dataplane.image.tag | default $.Chart.AppVersion }}
{{- else -}}
{{ include "agent.image" . }}
{{- end -}}
{{- end }}

{{- define "agent.fafnirImage" -}}
{{ .Values.image.fafnir.repository }}:{{ .Values.image.fafnir.tag }}
{{- end }}

{{- define "agent.routeHost" -}}
{{ .Values.route.hostname | default (printf "%s.%s" .Release.Name .Values.route.domain) }}
{{- end }}

{{- define "agent.publicHost" -}}
{{- if .Values.publicUrl.host -}}{{ .Values.publicUrl.host }}
{{- else if .Values.route.enabled -}}{{ include "agent.routeHost" . }}
{{- else -}}agent.{{ .Release.Namespace }}.svc.cluster.local
{{- end -}}
{{- end }}

{{- define "agent.behindProxy" -}}
{{- if and (not .Values.publicUrl.port) (or .Values.publicUrl.host .Values.route.enabled) }}true{{ end -}}
{{- end }}

{{- define "agent.publicUrl" -}}
{{ .Values.publicUrl.protocol }}://{{ include "agent.publicHost" . }}
{{- if .Values.publicUrl.port }}:{{ .Values.publicUrl.port }}{{ else if not (include "agent.behindProxy" .) }}:{{ .Values.httpPort }}{{ end }}
{{- end }}

{{/* agent.yaml: the repo template (the one `eunomia agent add` renders), with
     the advertised host instead of host.docker.internal. Kept as text, so its
     YAML anchors survive. */}}
{{- define "agent.config" -}}
{{- $port := toString .Values.httpPort -}}
{{- $publicPort := "null" -}}
{{- $internalPort := "null" -}}
{{- if .Values.publicUrl.port -}}
  {{- $publicPort = .Values.publicUrl.port | toString | quote -}}
  {{- if ne (toString .Values.publicUrl.port) $port }}{{ $internalPort = quote $port }}{{ end -}}
{{- else if include "agent.behindProxy" . -}}
  {{- $internalPort = quote $port -}}
{{- else -}}
  {{- $publicPort = quote $port -}}
{{- end -}}
{{- $host := printf "http_host: &http_host\n  protocol: %q\n  url: %q\n  port: %s\n  internal_port: %s\n" .Values.publicUrl.protocol (include "agent.publicHost" .) $publicPort $internalPort -}}
{{- $legal := .Values.identity.legalName | default (.Release.Name | splitList "-" | join " " | title | nospace) -}}
{{- $tpl := .Files.Get "files/config/agent.template.yaml" -}}
{{- $tpl = regexReplaceAll "(?s)http_host: &http_host\n.*?internal_port: null\n" $tpl $host -}}
{{- $tpl = $tpl | replace "${NAME}" .Release.Name | replace "${LEGAL_NAME}" $legal | replace "${VAT}" (required "identity.vat is required (deploy/scripts/new-identity.sh prints it)" .Values.identity.vat) -}}
{{- $tpl = $tpl | replace "password: \"ds_core_agent_redis\"" (printf "password: %q" .Values.redis.password) -}}
{{- $tpl = $tpl | replace "url: \"db\"" (printf "url: %q" .Values.database.host) | replace "port: \"5432\"" (printf "port: %q" (toString .Values.database.port)) -}}
{{- $tpl -}}
{{- end }}

{{- define "agent.fafnirConfig" -}}
{{- $cfg := .Files.Get "files/config/fafnir.template.yaml" | fromYaml -}}
{{- $_ := set $cfg.db_config "url" .Values.database.host -}}
{{- $_ := set $cfg.db_config "port" (toString .Values.database.port) -}}
{{- toYaml $cfg -}}
{{- end }}

{{- define "agent.waitForDb" -}}
- name: wait-db
  image: {{ .Values.database.image }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["sh", "-c", "until pg_isready -h {{ .Values.database.host }} -p {{ .Values.database.port }}; do sleep 2; done"]
{{- end }}

{{/* Pod spec shared by the control plane and the data plane: the same binary,
     its setup (derives the *.json keys, migrates the database; idempotent)
     as an init container, then `start`. */}}
{{- define "agent.podSpec" -}}
{{- $root := .root -}}
securityContext:
  fsGroup: 10001
initContainers:
  - name: vault
    image: {{ $root.Values.database.image }}
    imagePullPolicy: {{ $root.Values.image.pullPolicy }}
    command: ["sh", "-c", "mkdir -p /app/vault/secrets && cp /identity/* /dbsecret/db.json.example /app/vault/secrets/ && chmod -R a+rwX /app/vault"]
    volumeMounts:
      - {name: vault, mountPath: /app/vault}
      - {name: identity, mountPath: /identity, readOnly: true}
      - {name: db, mountPath: /dbsecret, readOnly: true}
  {{- include "agent.waitForDb" $root | nindent 2 }}
  - name: setup
    image: {{ .image }}
    imagePullPolicy: {{ $root.Values.image.pullPolicy }}
    args: ["setup", "-e", "/app/static/config/agent.yaml"]
    env: &env
      - {name: VAULT_PATH, value: /app/vault/secrets}
      - {name: VAULT_APP_DB, value: db.json.example}
      - {name: VAULT_APP_PRIV_KEY, value: private_key.json.example}
      - {name: VAULT_APP_PUB_PKEY, value: public_key.json.example}
      - {name: VAULT_APP_CERT, value: cert.json.example}
      - {name: RUST_BACKTRACE, value: "1"}
    volumeMounts: &mounts
      - {name: config, mountPath: /app/static/config/agent.yaml, subPath: agent.yaml}
      - {name: specs, mountPath: /app/static/specs/openapi}
      - {name: policies, mountPath: /app/static/policy_templates}
      - {name: vault, mountPath: /app/vault}
  # The compose `depends_on: wallet: service_healthy`: `start` exits if the
  # wallet does not answer.
  - name: wait-wallet
    image: {{ $root.Values.database.image }}
    imagePullPolicy: {{ $root.Values.image.pullPolicy }}
    command: ["bash", "-c", "until (exec 3<>/dev/tcp/wallet/7001) 2>/dev/null; do sleep 2; done"]
containers:
  - name: agent
    image: {{ .image }}
    imagePullPolicy: {{ $root.Values.image.pullPolicy }}
    args: {{ toJson .args }}
    env: *env
    volumeMounts: *mounts
    ports:
      - name: http
        containerPort: {{ $root.Values.httpPort }}
    readinessProbe:
      httpGet: {path: /api/v1/readiness, port: http}
      periodSeconds: 5
    # Not /readiness: ds-agent opens its Redis connection once, at boot, and
    # never reopens it. When Redis is replaced, /readiness still answers 200
    # while every cached call fails. The main catalog goes through Redis, so it
    # answers 500 then, and the pod is restarted with a fresh connection.
    livenessProbe:
      httpGet: {path: /api/v1/catalog-agent/catalogs/main, port: http}
      initialDelaySeconds: 60
      periodSeconds: 10
      failureThreshold: 3
    resources: {{- toYaml .resources | nindent 6 }}
volumes:
  - name: config
    configMap:
      name: agent-config
  - name: specs
    configMap:
      name: agent-specs
  - name: policies
    configMap:
      name: agent-policy-templates
  - name: identity
    secret:
      secretName: {{ $root.Values.identity.secretName }}
  - name: db
    secret:
      secretName: agent-db
  - name: vault
    emptyDir: {}
{{- end }}
