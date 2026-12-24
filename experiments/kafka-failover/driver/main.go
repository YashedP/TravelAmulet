//go:build failover

// Command driver does what run.py cannot do from outside the containers: it
// feeds the pipeline, audits what became of each message, and asks Kafka who
// leads. It uses the pipeline's own packages and settings.
//
// The build tag keeps it out of the shipped binaries' checks.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"github.com/twmb/franz-go/pkg/kmsg"

	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/events"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	commands := map[string]func(context.Context, []string) error{
		"migrate": migrate, "topics": topics, "state": state, "elect": elect, "topic": makeTopic, "topic-config": configureTopic,
		"feed": feed, "audit": audit, "write": write, "check": check,
	}

	if len(os.Args) < 2 || commands[os.Args[1]] == nil {
		fmt.Fprintln(os.Stderr, "usage: driver migrate|topics|state|elect|topic|topic-config|feed|audit|write|check")
		os.Exit(2)
	}

	if err := commands[os.Args[1]](ctx, os.Args[2:]); err != nil {
		fmt.Fprintln(os.Stderr, os.Args[1]+":", err)
		os.Exit(1)
	}
}

func brokers() kgo.Opt { return kgo.SeedBrokers(strings.Split(os.Getenv("KAFKA_BROKERS"), ",")...) }

func openDatabase(ctx context.Context) (*sqlx.DB, error) {
	return db.Init(ctx, "pgx", os.Getenv("DB_CONNECTION"))
}

func migrate(ctx context.Context, _ []string) error {
	database, err := openDatabase(ctx)
	if err != nil {
		return err
	}
	defer database.Close()

	return db.RunMigrations(database.DB, "pgx")
}

func topics(ctx context.Context, _ []string) error {
	client, err := kgo.NewClient(brokers())
	if err != nil {
		return err
	}
	defer client.Close()

	return events.EnsureTopics(ctx, kadm.NewClient(client))
}

// partition is one partition's state, for people and for run.py.
type partition struct {
	Topic    string  `json:"topic"`
	ID       int32   `json:"id"`
	Leader   int32   `json:"leader"`
	Replicas []int32 `json:"replicas"`
	InSync   []int32 `json:"in_sync"`
}

// state prints the leader of the controllers and the state of every partition.
// "complete" means that every copy of every partition is in sync.
func state(ctx context.Context, _ []string) error {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	client, err := kgo.NewClient(brokers(), kgo.DialTimeout(time.Second), kgo.RequestRetries(2))
	if err != nil {
		return err
	}
	defer client.Close()

	details, err := kadm.NewClient(client).ListTopicsWithInternal(ctx)
	if err != nil {
		return err
	}

	var partitions []partition

	complete := len(details) > 0

	for _, topic := range details.Sorted() {
		for _, p := range topic.Partitions.Sorted() {
			partitions = append(partitions, partition{topic.Topic, p.Partition, p.Leader, p.Replicas, p.ISR})
			complete = complete && p.Leader >= 0 && len(p.ISR) == len(p.Replicas)
		}
	}

	request := kmsg.NewPtrDescribeQuorumRequest()
	topic := kmsg.NewDescribeQuorumRequestTopic()
	topic.Topic = "__cluster_metadata"
	topic.Partitions = []kmsg.DescribeQuorumRequestTopicPartition{{Partition: 0}}
	request.Topics = append(request.Topics, topic)

	controller := int32(-1)
	if response, err := request.RequestWith(ctx, client); err == nil && len(response.Topics) == 1 {
		controller = response.Topics[0].Partitions[0].LeaderID
	}

	return json.NewEncoder(os.Stdout).Encode(map[string]any{"controller": controller, "complete": complete, "partitions": partitions})
}

// elect gives each partition back to its first broker, so that every run starts
// with the same spread.
func elect(ctx context.Context, _ []string) error {
	client, err := kgo.NewClient(brokers())
	if err != nil {
		return err
	}
	defer client.Close()

	_, err = kadm.NewClient(client).ElectLeaders(ctx, kadm.ElectPreferredReplica, nil)

	return err
}

// makeTopic makes a topic with one partition on chosen brokers. The first leads.
func makeTopic(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("topic", flag.ExitOnError)
	name := flags.String("name", "", "")
	on := flags.String("on", "", "brokers, such as 1,2")
	config := flags.String("config", "", "settings, such as min.insync.replicas=1,retention.ms=1000")
	_ = flags.Parse(args)

	client, err := kgo.NewClient(brokers())
	if err != nil {
		return err
	}
	defer client.Close()

	assignment := kmsg.NewCreateTopicsRequestTopicReplicaAssignment()
	for _, id := range strings.Split(*on, ",") {
		number, err := strconv.Atoi(id)
		if err != nil {
			return err
		}

		assignment.Replicas = append(assignment.Replicas, int32(number))
	}

	topic := kmsg.NewCreateTopicsRequestTopic()
	topic.Topic, topic.NumPartitions, topic.ReplicationFactor = *name, -1, -1
	topic.ReplicaAssignment = append(topic.ReplicaAssignment, assignment)

	for _, setting := range strings.Split(*config, ",") {
		key, value, _ := strings.Cut(setting, "=")
		entry := kmsg.NewCreateTopicsRequestTopicConfig()
		entry.Name, entry.Value = key, &value
		topic.Configs = append(topic.Configs, entry)
	}

	request := kmsg.NewPtrCreateTopicsRequest()
	request.Topics = append(request.Topics, topic)

	response, err := request.RequestWith(ctx, client)
	if err != nil {
		return err
	}

	return kerr.ErrorForCode(response.Topics[0].ErrorCode)
}

func configureTopic(ctx context.Context, args []string) error {
	client, err := kgo.NewClient(brokers())
	if err != nil {
		return err
	}
	defer client.Close()

	responses, err := kadm.NewClient(client).AlterTopicConfigs(ctx, []kadm.AlterConfig{{Name: args[1], Value: &args[2]}}, args[0])
	if err != nil {
		return err
	}

	return responses[0].Err
}

// attempt is what became of one message of `write`.
type attempt struct {
	ID    int64  `json:"id"`
	AtMS  int64  `json:"at_ms"`
	Error string `json:"error,omitempty"`
}

// write sends numbered messages one after the other and notes Kafka's answer
// to each. Unlike the pipeline it gives up on a message, to show the refusal.
func write(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("write", flag.ExitOnError)
	topic := flags.String("topic", "", "")
	acks := flags.String("acks", "all", "all or one")
	from := flags.Int64("from", 0, "the first number")
	count := flags.Int64("count", 100, "")
	seconds := flags.Int("seconds", 0, "write this long instead of -count")
	out := flags.String("out", "", "")
	_ = flags.Parse(args)

	required := kgo.AllISRAcks()
	if *acks == "one" {
		required = kgo.LeaderAck()
	}

	client, err := kgo.NewClient(brokers(), kgo.RequiredAcks(required), kgo.DisableIdempotentWrite(), kgo.DefaultProduceTopic(*topic),
		kgo.RecordRetries(0), kgo.RecordDeliveryTimeout(3*time.Second), kgo.ProduceRequestTimeout(time.Second), kgo.ProducerLinger(0))
	if err != nil {
		return err
	}
	defer client.Close()

	file, err := os.Create(*out)
	if err != nil {
		return err
	}
	defer file.Close()

	lines := json.NewEncoder(file)
	end := time.Now().Add(time.Duration(*seconds) * time.Second)
	outcomes := map[string]int{}

	for id := *from; ctx.Err() == nil; id++ {
		if (*seconds == 0 && id == *from+*count) || (*seconds > 0 && time.Now().After(end)) {
			break
		}

		line := attempt{ID: id}
		if err := client.ProduceSync(ctx, kgo.StringRecord(strconv.FormatInt(id, 10))).FirstErr(); err != nil {
			line.Error = reasonOf(err)
		}

		line.AtMS = time.Now().UnixMilli()

		if line.Error == "" {
			outcomes["acknowledged"]++
		} else {
			outcomes[line.Error]++
		}

		if err := lines.Encode(line); err != nil {
			return err
		}

		time.Sleep(20 * time.Millisecond)
	}

	return json.NewEncoder(os.Stdout).Encode(outcomes)
}

func reasonOf(err error) string {
	if refused, ok := errors.AsType[*kerr.Error](err); ok {
		return refused.Message
	}

	return err.Error()
}

// check compares what `write` was promised with what the topic holds.
func check(ctx context.Context, args []string) error {
	flags := flag.NewFlagSet("check", flag.ExitOnError)
	topic := flags.String("topic", "", "")
	_ = flags.Parse(args)

	held := map[int64]int{}

	if err := readTopic(ctx, *topic, 0, func(record *kgo.Record) error {
		id, err := strconv.ParseInt(string(record.Value), 10, 64)
		held[id]++

		return err
	}); err != nil {
		return err
	}

	acked, refused, lost, kept := 0, 0, []int64{}, 0

	for _, name := range flags.Args() {
		if err := readLines(name, func(line attempt) {
			switch {
			case line.Error != "":
				refused++

				if held[line.ID] > 0 {
					kept++
				}
			case held[line.ID] == 0:
				acked++

				lost = append(lost, line.ID)
			default:
				acked++
			}
		}); err != nil {
			return err
		}
	}

	slices.Sort(lost)

	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"acknowledged": acked, "acknowledged_and_lost": len(lost), "refused": refused, "refused_but_stored": kept, "stored": len(held),
	})
}

func readLines[T any](name string, handle func(T)) error {
	file, err := os.Open(name)
	if err != nil {
		return err
	}
	defer file.Close()

	for decoder := json.NewDecoder(file); decoder.More(); {
		var line T
		if err := decoder.Decode(&line); err != nil {
			return err
		}

		handle(line)
	}

	return nil
}

// readTopic hands over every message since a time, in the order of each partition.
func readTopic(ctx context.Context, topic string, sinceMS int64, handle func(*kgo.Record) error) error {
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()

	admin, err := kgo.NewClient(brokers())
	if err != nil {
		return err
	}
	defer admin.Close()

	starts, err := kadm.NewClient(admin).ListOffsetsAfterMilli(ctx, sinceMS, topic)
	if err != nil {
		return err
	}

	ends, err := kadm.NewClient(admin).ListEndOffsets(ctx, topic)
	if err != nil {
		return err
	}

	if err := errors.Join(starts.Error(), ends.Error()); err != nil {
		return err
	}

	left := map[int32]int64{}
	from := map[string]map[int32]kgo.Offset{topic: {}}

	ends.Each(func(end kadm.ListedOffset) {
		if start, ok := starts.Lookup(topic, end.Partition); ok && start.Offset >= 0 && start.Offset < end.Offset {
			left[end.Partition] = end.Offset
			from[topic][end.Partition] = kgo.NewOffset().At(start.Offset)
		}
	})

	if len(left) == 0 {
		return nil
	}

	client, err := kgo.NewClient(brokers(), kgo.ConsumePartitions(from))
	if err != nil {
		return err
	}
	defer client.Close()

	for len(left) > 0 {
		fetches := client.PollFetches(ctx)
		if ctx.Err() != nil {
			return fmt.Errorf("read %s: %w", topic, ctx.Err())
		}

		for _, record := range fetches.Records() {
			end, open := left[record.Partition]
			if !open {
				continue
			}

			if record.Offset < end {
				if err := handle(record); err != nil {
					return err
				}
			}

			if record.Offset >= end-1 {
				delete(left, record.Partition)
			}
		}
	}

	return nil
}
