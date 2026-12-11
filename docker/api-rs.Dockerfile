# The runtime image holds one dynamically linked binary on distroless: no shell, no
# package manager, a non-root user.
FROM rust:1.97.0-slim-trixie AS builder

# The image's toolchain matches api-rs/rust-toolchain.toml; naming it skips
# rustup's component install (clippy, rustfmt) that only CI needs.
ENV RUSTUP_TOOLCHAIN=1.97.0 CARGO_TERM_COLOR=never
WORKDIR /src/api-rs

# Dependencies first, against a stub main, so a source change reuses this layer.
COPY api-rs/Cargo.toml api-rs/Cargo.lock ./
RUN mkdir src && echo 'fn main() {}' > src/main.rs \
  && cargo build --release --locked \
  && rm -rf src target/release/deps/bikemapy_api* target/release/bikemapy-api \
    target/release/.fingerprint/bikemapy-api-*

COPY api-rs/src ./src
RUN touch src/*.rs && cargo build --release --locked

FROM gcr.io/distroless/cc-debian13:nonroot

COPY --from=builder /src/api-rs/target/release/bikemapy-api /usr/local/bin/bikemapy-api
ENV API_RS_BIND=0.0.0.0:8001
EXPOSE 8001
USER nonroot
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD ["/usr/local/bin/bikemapy-api", "healthcheck"]
ENTRYPOINT ["/usr/local/bin/bikemapy-api"]
