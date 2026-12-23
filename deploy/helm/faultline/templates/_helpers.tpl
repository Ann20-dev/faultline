{{/* Labels every resource of a component carries. */}}
{{- define "faultline.labels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/part-of: faultline
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
{{- end }}

{{- define "faultline.selector" -}}
app.kubernetes.io/name: {{ .name }}
{{- end }}

{{- define "faultline.image" -}}
{{ .root.Values.image.registry }}/{{ .root.Values.image.prefix }}{{ .c.image }}:{{ .root.Values.image.tag }}
{{- end }}

{{/* A value taken from the shared Secret. */}}
{{- define "faultline.secretEnv" -}}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ .root.Values.secretName }}
      key: {{ .key }}
{{- end }}

{{/*
Environment per role. Passwords come from the Secret; URLs reference them with
$(VAR), which Kubernetes expands from variables defined EARLIER in the list.
*/}}
{{- define "faultline.env" -}}
{{- $v := .root.Values -}}
{{- $pg := $v.data.postgresHost -}}
{{- if eq .c.env "payments" }}
{{ include "faultline.secretEnv" (dict "root" .root "name" "PAYMENTS_DB_PASSWORD" "key" "payments-db-password") }}
{{ include "faultline.secretEnv" (dict "root" .root "name" "PAYMENTS_PROVIDER_SECRET" "key" "provider-callback-secret") }}
- name: PAYMENTS_DATABASE_URL
  value: postgresql://payments:$(PAYMENTS_DB_PASSWORD)@{{ $pg }}:5432/payments
- { name: PAYMENTS_NATS_URL, value: {{ $v.data.natsUrl }} }
- { name: PAYMENTS_PROVIDER_URL, value: "http://provider-sim:8000" }
- { name: PAYMENTS_CALLBACK_URL, value: "http://payments-api:8000/callbacks/provider" }
- { name: PAYMENTS_SWEEP_AFTER_S, value: "10" }
{{- else if eq .c.env "ledger" }}
{{ include "faultline.secretEnv" (dict "root" .root "name" "LEDGER_DB_PASSWORD" "key" "ledger-db-password") }}
- name: LEDGER_DATABASE_URL
  value: postgresql://ledger:$(LEDGER_DB_PASSWORD)@{{ $pg }}:5432/ledger
- { name: LEDGER_NATS_URL, value: {{ $v.data.natsUrl }} }
{{- else if eq .c.env "provider" }}
{{ include "faultline.secretEnv" (dict "root" .root "name" "PROVIDER_CALLBACK_SECRET" "key" "provider-callback-secret") }}
{{- else if eq .c.env "reconciler" }}
{{ include "faultline.secretEnv" (dict "root" .root "name" "RECONCILER_DB_PASSWORD" "key" "reconciler-db-password") }}
- name: RECONCILER_PAYMENTS_DATABASE_URL
  value: postgresql://reconciler:$(RECONCILER_DB_PASSWORD)@{{ $pg }}:5432/payments
- name: RECONCILER_LEDGER_DATABASE_URL
  value: postgresql://reconciler:$(RECONCILER_DB_PASSWORD)@{{ $pg }}:5432/ledger
- { name: RECONCILER_PROVIDER_URL, value: "http://provider-sim:8000" }
- { name: RECONCILER_INTERVAL_S, value: "5" }
- { name: RECONCILER_GRACE_S, value: "10" }
{{- end }}
{{- end }}
