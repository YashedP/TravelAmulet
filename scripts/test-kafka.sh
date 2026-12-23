#!/bin/sh
# A temporary Kafka for tests, with the cluster's own server.properties and its
# data in memory.
#
#   scripts/test-kafka.sh start         prints "<container id> <host:port>"
#   scripts/test-kafka.sh stop <id>
set -eu

IMAGE="${KAFKA_IMAGE:-apache/kafka:4.3.2}"
root="$(cd "$(dirname "$0")/.." && pwd)"

case "${1:-}" in
start)
	# Kafka tells its clients which address to use, and Docker picks the port only
	# when the container starts. So the container waits until it is told.
	# /tmp allows programs because Kafka unpacks its zstd library there.
	container="$(docker run --detach --rm --publish 127.0.0.1::9092 \
		--tmpfs /tmp:uid=1000,exec --tmpfs /var/lib/kafka/data:uid=1000 \
		--volume "$root/deploy/platform/kafka:/config:ro" \
		--env KAFKA_HEAP_OPTS="-Xms128m -Xmx256m" --env LOG_DIR=/tmp/logs \
		--env KAFKA_LOG4J_OPTS=-Dlog4j2.configurationFile=/config/log4j2.yaml \
		--env KAFKA_JVM_PERFORMANCE_OPTS="-XX:+UseSerialGC -XX:SharedArchiveFile=/opt/kafka/kafka.jsa" \
		--entrypoint sh "$IMAGE" -c '
			until [ -s /tmp/port ]; do sleep 0.1; done
			sed "s#^advertised.listeners=.*#advertised.listeners=PLAINTEXT://127.0.0.1:$(cat /tmp/port)#" \
				/config/server.properties > /tmp/server.properties
			/opt/kafka/bin/kafka-storage.sh format --cluster-id bm9uZS1vZi15b3VyLWJ1cw \
				--config /tmp/server.properties &&
			exec /opt/kafka/bin/kafka-server-start.sh /tmp/server.properties')"
	port="$(docker port "$container" 9092/tcp | head -n 1 | sed 's/.*://')"
	docker exec "$container" sh -c "echo $port > /tmp/port"
	attempts=0
	until docker logs "$container" 2>&1 | grep -q 'Kafka Server started'; do
		attempts=$((attempts + 1))
		if [ "$attempts" -ge 120 ]; then
			docker logs "$container" >&2 || true
			docker stop --time 1 "$container" >/dev/null || true
			echo "Kafka did not start" >&2
			exit 1
		fi
		sleep 0.5
	done
	echo "$container 127.0.0.1:$port"
	;;
stop)
	docker stop --time 1 "$2" >/dev/null
	;;
*)
	echo "usage: $0 start | stop <container id>" >&2
	exit 2
	;;
esac
