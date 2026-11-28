# maruvan-core

Core library of Maruvan: data model, project file format (`project.yaml`), plugin API,
exit codes and the self-description used by AI agents. The CLI (`maruvan`) and, later,
the server are thin interfaces over this package (ADR-0010).

The plugin API is unstable until 1.0 (`PLUGIN_API_VERSION` in `maruvan_core.plugin_api`).
