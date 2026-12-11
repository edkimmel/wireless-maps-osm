# syntax=docker/dockerfile:1
FROM maven:3.9-eclipse-temurin-25 AS tiles
WORKDIR /build
COPY tiles/pom.xml .
RUN mvn -B -q dependency:go-offline
COPY tiles/src ./src
COPY config /config
RUN mvn -B -q package

FROM eclipse-temurin:25-jre-noble
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/wmo
ENV PATH=/opt/wmo/bin:$PATH \
    WMO_TILES_JAR=/opt/wmo/wireless-maps-osm-tiles.jar
COPY --from=tiles /build/target/wireless-maps-osm-tiles.jar /opt/wmo/
WORKDIR /src
COPY pyproject.toml README.md LICENSE DATA_LICENSE.md ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /src
ARG WMO_GIT_COMMIT=""
ENV WMO_GIT_COMMIT=${WMO_GIT_COMMIT}
WORKDIR /data
ENTRYPOINT ["wmo"]
CMD ["--help"]
