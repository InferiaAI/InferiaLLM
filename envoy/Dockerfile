# Retain the upstream Envoy binary while updating the Debian runtime independently.
FROM envoyproxy/envoy:distroless-v1.40.2@sha256:09ca6f2140a61ad8df11779a4a30d52b48433d444466328494f9188c9c35eded AS upstream
FROM gcr.io/distroless/cc-debian13:nonroot@sha256:147226966a55b5d45e282d5c504872f2b0abcc2ef2a3a7eba44f8e175f872bdd
COPY --from=upstream /usr/local/bin/envoy /usr/local/bin/envoy
COPY --chown=65532:65532 --chmod=0444 envoy.yaml /etc/envoy.yaml
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/envoy"]
CMD ["-c", "/etc/envoy.yaml"]
