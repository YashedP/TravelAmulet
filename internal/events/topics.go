// Package events is the pipeline's contract with Kafka: the topics, the names
// of the consumer groups, and how a message and its trace are written and read.
// The messages themselves are in events/, and docs/live-updates.md explains the
// choices.
package events

import "time"

// The topics. A change that old readers cannot read needs a new topic, not a
// new meaning for an old one.
const (
	TopicWikiEdits         = "wiki.edits"
	TopicPageChanges       = "wikivoyage.page-changes"
	TopicEmbeddingRequests = "wikivoyage.embedding-requests"
	TopicDeadLetters       = "wikivoyage.dead-letters"
)

// The consumer groups. A group's name is where Kafka keeps its place, so
// renaming one starts it again from the oldest message.
const (
	GroupFilter = "pipeline-filter"
	GroupFetch  = "pipeline-fetch"
	GroupWorker = "embedding-worker"
	GroupReplay = "dead-letter-replay"
)

const (
	mebibyte = 1 << 20
	day      = 24 * time.Hour
)

// Topic is one topic's settings. Time and size both limit what it keeps, and
// whichever is reached first wins.
type Topic struct {
	Name       string
	Partitions int32
	// Retention is how long a message is kept.
	Retention time.Duration
	// PartitionBytes caps each partition. Kafka deletes whole segments, so a
	// partition can exceed this by one segment.
	PartitionBytes int64
	SegmentBytes   int64
	// FlushEachMessage waits for the disk before a message is acknowledged. With
	// one broker no other machine has a copy, so without it a power cut loses
	// what was acknowledged in the last second.
	FlushEachMessage bool
}

// MaxBytes is the most disk space the topic can take, indexes left out.
func (t Topic) MaxBytes() int64 {
	return int64(t.Partitions) * (t.PartitionBytes + t.SegmentBytes)
}

// Topics lists every topic. `pipeline topics` makes the broker match it.
//
//nolint:mnd // This table is where the numbers get their names.
func Topics() []Topic {
	return []Topic{
		{
			// About 45 messages a second. Three partitions are more than that
			// needs; they let a slow reader of the future run three copies. A lost
			// second is read again from the feed, so it does not wait for the disk.
			Name: TopicWikiEdits, Partitions: 3, Retention: day,
			PartitionBytes: 1024 * mebibyte, SegmentBytes: 64 * mebibyte,
		},
		{
			// One partition: its reader asks Wikivoyage one question at a time.
			Name: TopicPageChanges, Partitions: 1, Retention: 7 * day,
			PartitionBytes: 64 * mebibyte, SegmentBytes: 16 * mebibyte, FlushEachMessage: true,
		},
		{
			// At most as many workers as partitions can work at once. Two run here.
			// Adding partitions later sends a page's requests to another partition,
			// which is harmless because their order does not matter.
			Name: TopicEmbeddingRequests, Partitions: 4, Retention: 7 * day,
			PartitionBytes: 64 * mebibyte, SegmentBytes: 16 * mebibyte, FlushEachMessage: true,
		},
		{
			// Someone has to look at these, and that can take a while.
			Name: TopicDeadLetters, Partitions: 1, Retention: 30 * day,
			PartitionBytes: 64 * mebibyte, SegmentBytes: 16 * mebibyte, FlushEachMessage: true,
		},
	}
}
