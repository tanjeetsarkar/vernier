{{/*
Expand the name of the chart.
*/}}
{{- define "vernier.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "vernier.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Common labels.
*/}}
{{- define "vernier.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: vernier
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end -}}

{{/*
Selector labels for a component.
*/}}
{{- define "vernier.componentLabels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app: {{ .component }}
{{- end -}}

{{/*
Render container image reference, preferring immutable digest when provided.
*/}}
{{- define "vernier.image" -}}
{{- if .digest -}}
{{- printf "%s@%s" .repository .digest -}}
{{- else -}}
{{- printf "%s:%s" .repository .tag -}}
{{- end -}}
{{- end -}}

{{/*
ServiceAccount name.
*/}}
{{- define "vernier.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "vernier.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/*
Resolved S3 endpoint URL (defaults to in-cluster MinIO when enabled).
*/}}
{{- define "vernier.s3EndpointUrl" -}}
{{- if .Values.env.s3EndpointUrl -}}
{{- .Values.env.s3EndpointUrl -}}
{{- else if .Values.minio.enabled -}}
{{- printf "http://vernier-minio:%v" .Values.minio.port -}}
{{- else -}}
{{- "" -}}
{{- end -}}
{{- end -}}

{{/*
Resolved SearXNG URL (defaults to in-cluster Service when searxng.enabled=true).
*/}}
{{- define "vernier.webSearchUrl" -}}
{{- if .Values.env.webSearchUrl -}}
{{- .Values.env.webSearchUrl -}}
{{- else if .Values.searxng.enabled -}}
{{- printf "http://searxng:%v" .Values.searxng.port -}}
{{- else -}}
{{- "" -}}
{{- end -}}
{{- end -}}

{{/*
Resolved Docling Serve URL (defaults to in-cluster Service when docling.enabled=true).
*/}}
{{- define "vernier.doclingUrl" -}}
{{- if .Values.env.doclingUrl -}}
{{- .Values.env.doclingUrl -}}
{{- else if .Values.docling.enabled -}}
{{- printf "http://docling:%v" .Values.docling.port -}}
{{- else -}}
{{- "" -}}
{{- end -}}
{{- end -}}

{{/*
InitContainer that waits until PostgreSQL accepts asyncpg connections.
*/}}
{{- define "vernier.waitForPostgres" -}}
- name: wait-for-pg
  image: {{ include "vernier.image" .Values.images.core }}
  imagePullPolicy: {{ .Values.images.core.pullPolicy }}
  securityContext:
    {{- toYaml .Values.containerSecurityContext | nindent 4 }}
  env:
    - name: OMNI_DATABASE_URL
      valueFrom:
        secretKeyRef:
          name: {{ .Values.secrets.coreSecretName }}
          key: OMNI_DATABASE_URL
  command:
    - python
    - -c
    - |
      import asyncio, os, sys, time, asyncpg
      raw = os.environ["OMNI_DATABASE_URL"]
      dsn = "postgresql://" + raw.removeprefix("postgresql+asyncpg://") if raw.startswith("postgresql+asyncpg://") else ("postgresql://" + raw.removeprefix("postgres://") if raw.startswith("postgres://") else raw)
      async def main():
          deadline = time.monotonic() + 180
          while True:
              try:
                  conn = await asyncpg.connect(dsn, timeout=4)
                  await conn.close()
                  return
              except Exception as exc:
                  if time.monotonic() >= deadline:
                      print(f"postgres wait timed out: {exc}", file=sys.stderr)
                      sys.exit(1)
                  await asyncio.sleep(2)
      asyncio.run(main())
{{- end -}}

{{/*
InitContainer that waits until Alembic migration reaches expectedSchemaVersion.
*/}}
{{- define "vernier.waitForSchema" -}}
- name: wait-for-schema
  image: {{ include "vernier.image" .image }}
  imagePullPolicy: {{ .image.pullPolicy }}
  securityContext:
    {{- toYaml .root.Values.containerSecurityContext | nindent 4 }}
  env:
    - name: OMNI_DATABASE_URL
      valueFrom:
        secretKeyRef:
          name: {{ .secretName }}
          key: OMNI_DATABASE_URL
    - name: EXPECTED_SCHEMA_VERSION
      value: {{ .root.Values.env.expectedSchemaVersion | quote }}
  command:
    - python
    - -c
    - |
      import asyncio, os, sys, time, asyncpg
      raw = os.environ["OMNI_DATABASE_URL"]
      dsn = "postgresql://" + raw.removeprefix("postgresql+asyncpg://") if raw.startswith("postgresql+asyncpg://") else ("postgresql://" + raw.removeprefix("postgres://") if raw.startswith("postgres://") else raw)
      want = int(os.environ["EXPECTED_SCHEMA_VERSION"])
      async def main():
          deadline = time.monotonic() + 240
          while True:
              try:
                  conn = await asyncpg.connect(dsn, timeout=4)
                  try:
                      ver = await conn.fetchval("SELECT value FROM meta WHERE key='schema_version'")
                  finally:
                      await conn.close()
                  if ver is not None and int(ver) >= want:
                      return
              except Exception:
                  pass
              if time.monotonic() >= deadline:
                  print(f"schema_version >= {want} wait timed out", file=sys.stderr)
                  sys.exit(1)
              await asyncio.sleep(2)
      asyncio.run(main())
{{- end -}}
