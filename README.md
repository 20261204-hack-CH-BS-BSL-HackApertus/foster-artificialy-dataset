# Foster Artificialy dataset

Prepare a private invoice training corpus and record field reviews in SQLite. The default job runs seven tests with generated fixtures. Both commands use Python's standard library.

Prepara un corpus privado de facturas y guarda las revisiones de campos en SQLite. La tarea predeterminada ejecuta siete pruebas con datos generados. Ambas herramientas usan la biblioteca estándar de Python.

## Linux sandbox · Entorno Linux

Build in Azure or another authorized Linux sandbox, from a checkout containing only the deployment files and Python sources. Compose is for local development within that sandbox. For a remote build service, upload only `Dockerfile`, `.dockerignore`, `invoice_schema.py`, `ledger.py`, `prepare.py`, `review.py`, `test_prepare.py` and `test_review.py`.

Compile en Azure u otro entorno Linux autorizado, desde una copia que contenga únicamente los archivos de despliegue y el código Python. Compose sirve para desarrollo local dentro del entorno. Para una compilación remota, transfiera exclusivamente los ocho archivos indicados arriba.

```sh
# First setup / Primera configuración
test -e .env || (umask 077 && cp .env.example .env)
docker compose build verify
docker compose run --rm --no-deps verify
```

To use a published image, set `DATASET_IMAGE` in `.env` to its registry reference, then run `docker compose pull verify` and `docker compose run --rm --no-deps verify`. The verifier mounts no input or state. All jobs run with networking disabled.

Para usar una imagen publicada, asigne a `DATASET_IMAGE` en `.env` su referencia de registro y ejecute los comandos anteriores de descarga y verificación. El verificador no monta datos ni estado. Todas las tareas se ejecutan sin red.

## Preparation and review · Preparación y revisión

In `.env`, set `DATASET_INPUT_DIR` to an existing directory containing only the authorized CSV, JSON schema and optional ledger. The mounted inputs must be readable by UID 65532. The examples use `train.csv` and `schema.json`. Each preparation requires a fresh child of the persistent `/output` volume. To include a ledger, append `--ledger /input/ledger.sqlite` to the preparation flags.

En `.env`, asigne a `DATASET_INPUT_DIR` un directorio existente que contenga solo el CSV autorizado, el esquema JSON y, de forma opcional, el registro contable. El UID 65532 necesita acceso de lectura. Cada preparación requiere un subdirectorio nuevo del volumen persistente `/output`. Para incluir el registro contable, añada `--ledger /input/ledger.sqlite`.

```sh
docker compose run --rm prepare \
  --train-csv /input/train.csv --schema /input/schema.json --output-dir /output/run-1
```

For a field in the generated review queue, set `SOURCE_SHA256`, `SOURCE_ID` and `FIELD` to its three identifiers. Review reads the output volume and stores revisions in the separate `/state` volume. The `list` command prints its response to your terminal. Use `append --help` to see the options for recording evidence and corrections.

Para un campo de la cola de revisión generada, asigne sus tres identificadores a `SOURCE_SHA256`, `SOURCE_ID` y `FIELD`. La revisión lee el volumen de salida y guarda sus revisiones en el volumen separado `/state`. El comando `list` muestra su respuesta en la terminal. Consulte `append --help` para registrar pruebas y correcciones.

```sh
docker compose run --rm review --queue /output/run-1/review-queue.jsonl \
  --database /state/reviews.sqlite --source-sha256 "$SOURCE_SHA256" \
  --source-id "$SOURCE_ID" --field "$FIELD" list
```

## Apple silicon

Azure Container Registry run `dtds` passed all seven synthetic tests on the Ubuntu 24.04 ARM64 image below. On the verification Mac, Apple `container` 1.0.0 help confirmed the command syntax. Its API server was unregistered, so native macOS execution remains unverified. Sign in to the project's registry with your own account.

La compilación `dtds` de Azure Container Registry superó las siete pruebas con datos generados en la imagen ARM64 de Ubuntu 24.04 indicada abajo. En el Mac de verificación, la ayuda de Apple `container` 1.0.0 confirmó la sintaxis. El servidor de API estaba sin registrar, por lo que queda pendiente la ejecución nativa en macOS. Autentíquese en el registro del proyecto con su cuenta.

```sh
DATASET_ARM64_IMAGE=acrapertus8e27a79552.azurecr.io/foster-artificialy-dataset@sha256:179374f78545bdc23d0c3d2ef27e6a708ee3c61602cfb3d77a87391e54f12484
container system start
container registry login acrapertus8e27a79552.azurecr.io
container image pull --platform linux/arm64 "$DATASET_ARM64_IMAGE"
container run --rm --platform linux/arm64 "$DATASET_ARM64_IMAGE"
```
