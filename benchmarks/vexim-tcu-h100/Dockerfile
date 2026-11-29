FROM rust:1.85-bookworm AS compiler
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN cargo build --locked --release

FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 g++ make yosys=0.33-5build2 verilator=5.020-1 \
    nextpnr-ecp5=0.6-3build5 nextpnr-ecp5-chipdb=0.6-3build5 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=compiler /src/target/release/veximc /usr/local/bin/veximc
