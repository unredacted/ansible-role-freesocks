# Tool images the workflows `docker run`. Never built.
#
# Dependabot does not read a `docker run` ref in a workflow, so each tool is a
# FROM line here, where it does (.github/dependabot.yml), and the workflows read
# the ref from this file. One digest-pinned
# `FROM <name>:<tag>@sha256:<digest> AS <stage>` line each.

# image-scan.yml. The vulnerability database is fetched fresh on every run.
FROM anchore/grype:v0.124.0@sha256:4a04a5aa499cf7b31034a7a64adc098d642ab35b76535db878503dfacf8e9a77 AS grype
