#!/bin/sh
# One broker of three: broker.sh ID
#
# The shell stays when Kafka dies, because the container's end would delete the
# data, which is in memory. So `kill -9` is what it is on a real machine: the
# process is gone and its files and the system's file cache are not.
#   /tmp/pid  Kafka's process
#   /tmp/run  make this file to start Kafka again
set -eu

# Java takes the last of two equal names.
{
	cat /config/server.properties
	cat <<-EOF

	node.id=$1
	controller.quorum.voters=1@kafka1-brokers:9093,2@kafka2-brokers:9093,3@kafka3-brokers:9093
	listeners=PLAINTEXT://:9092,BROKERS://:9094,CONTROLLER://:9093
	advertised.listeners=PLAINTEXT://kafka$1:9092,BROKERS://kafka$1-brokers:9094
	listener.security.protocol.map=PLAINTEXT:PLAINTEXT,BROKERS:PLAINTEXT,CONTROLLER:PLAINTEXT
	inter.broker.listener.name=BROKERS

	default.replication.factor=3
	min.insync.replicas=2
	unclean.leader.election.enable=false
	offsets.topic.replication.factor=3
	transaction.state.log.replication.factor=3
	transaction.state.log.min.isr=2
	share.coordinator.state.topic.replication.factor=3
	share.coordinator.state.topic.min.isr=2
	EOF
} >/tmp/server.properties

/opt/kafka/bin/kafka-storage.sh format --cluster-id bm9uZS1vZi15b3VyLWJ1cw --config /tmp/server.properties
touch /tmp/run
while :; do
	until [ -e /tmp/run ]; do sleep 0.1; done
	/opt/kafka/bin/kafka-server-start.sh /tmp/server.properties &
	echo $! >/tmp/pid
	wait $! || true
	rm -f /tmp/run
	echo "Kafka $1 ended"
done
