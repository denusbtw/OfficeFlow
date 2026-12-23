{{- define "of.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}{{ .Release.Name | trunc 50 | trimSuffix "-" }}
{{- else -}}{{ printf "%s-%s" .Release.Name .Chart.Name | trunc 50 | trimSuffix "-" }}{{- end -}}
{{- end -}}

{{- define "of.name" -}}{{ include "of.fullname" .root }}-{{ .component }}{{- end -}}

{{- define "of.labels" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/part-of: {{ .root.Values.global.partOf }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end -}}

{{- define "of.selector" -}}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* image: registry/repository@digest (per-component digest) or registry/repository:tag */}}
{{- define "of.image" -}}
{{- $i := .root.Values.image -}}
{{- $digest := default "" .digest -}}
{{- if $digest -}}{{ printf "%s/%s@%s" $i.registry .repository $digest }}
{{- else -}}{{ printf "%s/%s:%s" $i.registry .repository (default .root.Chart.AppVersion $i.tag) }}{{- end -}}
{{- end -}}

{{- define "of.podSecurity" -}}
securityContext:
  {{- toYaml .root.Values.podSecurityContext | nindent 2 }}
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
{{- with .root.Values.global.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
automountServiceAccountToken: false
{{- end -}}

{{- define "of.platformEnv" -}}
envFrom:
  - configMapRef:
      name: {{ include "of.name" (dict "root" .root "component" "platform") }}
  - secretRef:
      name: {{ required "platformApi.existingSecret is required" .root.Values.platformApi.existingSecret }}
{{- end -}}

{{- define "of.aiEnv" -}}
envFrom:
  - configMapRef:
      name: {{ include "of.name" (dict "root" .root "component" "ai") }}
  - secretRef:
      name: {{ required "aiAgent.existingSecret is required" .root.Values.aiAgent.existingSecret }}
{{- end -}}

{{- define "of.validate" -}}
{{- $env := .Values.global.environment -}}
{{- if not (has $env (list "development" "staging" "production")) -}}
{{- fail "global.environment must be development, staging or production" -}}
{{- end -}}
{{- if and .Values.localSecrets.create (eq $env "production") -}}
{{- fail "localSecrets.create must not be used with global.environment=production" -}}
{{- end -}}
{{- if and (eq $env "production") (ne (toString .Values.platformApi.config.COOKIE_SECURE) "true") -}}
{{- fail "production requires platformApi.config.COOKIE_SECURE=true" -}}
{{- end -}}
{{- if and (eq $env "production") .Values.aiAgent.enabled (eq .Values.aiAgent.config.LLM_PROVIDER "fake") -}}
{{- fail "LLM_PROVIDER=fake is a test implementation; not allowed in production" -}}
{{- end -}}
{{- if .Values.image.digest -}}
{{- fail "shared image.digest is not supported; pin per-component web.imageDigest, platformApi.imageDigest, and aiAgent.imageDigest" -}}
{{- end -}}
{{- if and (eq $env "production") .Values.ingress.enabled (not .Values.ingress.tls.enabled) -}}
{{- fail "production ingress requires TLS (session cookies are Secure)" -}}
{{- end -}}
{{- end -}}
