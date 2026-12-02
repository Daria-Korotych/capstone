# Build and download stages run on the build host's own architecture (the jar and YCSB libs are architecture-independent), so a cross-platform build needs no emulation.
FROM --platform=$BUILDPLATFORM maven:3-eclipse-temurin-17 AS build
WORKDIR /src
COPY ycsb-binding/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY ycsb-binding/src src
RUN mvn -q -B package

FROM --platform=$BUILDPLATFORM alpine:3 AS ycsb
ARG YCSB_VERSION=0.17.0
# Only lib/ is needed (core jar and its dependencies); bindings for other databases are skipped.
RUN apk add --no-cache curl tar \
    && mkdir /ycsb \
    && curl -fsSL "https://github.com/brianfrankcooper/YCSB/releases/download/${YCSB_VERSION}/ycsb-${YCSB_VERSION}.tar.gz" \
      | tar -xz -C /ycsb --strip-components=1 "ycsb-${YCSB_VERSION}/lib"

FROM eclipse-temurin:17-jre
COPY --from=ycsb /ycsb /ycsb
COPY --from=build /src/target/kv-ycsb.jar /opt/kv-ycsb.jar
COPY workloads /workloads
ENTRYPOINT ["java", "-cp", "/ycsb/lib/*:/opt/kv-ycsb.jar", "site.ycsb.Client", "-db", "kv.ycsb.KvClient"]
