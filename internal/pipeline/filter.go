package pipeline

import (
	"context"
	"fmt"
	"strconv"
	"strings"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

// Filter copies the changes of Wikivoyage's articles from wiki.edits to
// wikivoyage.page-changes. It keeps nothing itself.
type Filter struct {
	kafka kafkaClient
}

func NewFilter(kafka kafkaClient) *Filter {
	return &Filter{kafka: kafka}
}

func (f *Filter) Run(ctx context.Context) error {
	return consume(ctx, f.kafka, "filter", f.handle)
}

func (f *Filter) handle(ctx context.Context, record *kgo.Record) error {
	var edit eventsv1.WikiEdit
	if err := decode(record, &edit); err != nil {
		return err
	}

	change := selectChange(&edit)
	if change == nil {
		return nil
	}

	ctx, span := telemetry.Tracer().Start(events.TraceContext(ctx, record), "select edit", trace.WithSpanKind(trace.SpanKindConsumer),
		trace.WithAttributes(attribute.String("change.key", change.GetChangeKey())))
	defer span.End()

	err := f.publish(ctx, change)
	markSpan(span, err)

	return err
}

func (f *Filter) publish(ctx context.Context, change *eventsv1.PageChange) error {
	message, err := events.NewRecord(ctx, events.TopicPageChanges, change.GetTitle(), change)
	if err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	if err := f.kafka.ProduceSync(ctx, message).FirstErr(); err != nil {
		return fmt.Errorf("publish page change: %w", err)
	}

	return nil
}

// linkBot is in the summaries of InternetArchiveBot, which checks links. Wikivoyage
// does not always mark its edits as a bot's.
const linkBot = "#IABot"

// selectChange returns what an edit means for our articles, or nil when it means
// nothing.
func selectChange(edit *eventsv1.WikiEdit) *eventsv1.PageChange {
	if edit.GetWiki() != Wiki {
		return nil
	}

	section, note := describeEdit(edit.GetComment(), edit.GetAnonymous())
	bot := edit.GetBot() || strings.Contains(edit.GetComment(), linkBot)
	change := &eventsv1.PageChange{
		Title:              edit.GetTitle(),
		RevisionId:         edit.GetRevisionId(),
		PreviousRevisionId: edit.GetPreviousRevisionId(),
		Section:            section,
		Note:               note,
		EditedAt:           edit.GetEditedAt(),
		ReadAt:             edit.GetReadAt(),
		Bot:                &bot,
	}

	switch edit.GetType() {
	case "edit", "new":
		if edit.GetNamespace() != 0 || edit.GetRevisionId() == 0 {
			return nil
		}

		change.Kind = eventsv1.PageChange_KIND_EDIT
		change.ChangeKey = "rev:" + strconv.FormatInt(edit.GetRevisionId(), 10)

		if edit.Length != nil {
			// A new page has no previous length.
			size := edit.GetLength() - edit.GetPreviousLength()
			change.BytesChanged = &size
		}
	case "log":
		if !concernsArticle(edit) {
			return nil
		}

		change.ChangeKey = "log:" + strconv.FormatInt(edit.GetLogId(), 10)
		change.NewTitle = edit.GetLogTarget()

		switch edit.GetLogType() {
		case "move":
			change.Kind = eventsv1.PageChange_KIND_MOVE
		case "delete":
			// "revision" and "event" hide a text or a log line; the page stays.
			if action := edit.GetLogAction(); action != "restore" && !strings.HasPrefix(action, "delete") {
				return nil
			}

			change.Kind = eventsv1.PageChange_KIND_DELETE_OR_RESTORE
		default:
			return nil
		}
	default:
		// "categorize" repeats what the edit said.
		return nil
	}

	return change
}

// concernsArticle is true when a page is, or by a move becomes, an article. A
// title with a colon can be one, and then asking Wikivoyage settles it.
func concernsArticle(edit *eventsv1.WikiEdit) bool {
	target := edit.GetLogTarget()

	return edit.GetNamespace() == 0 || (target != "" && !strings.Contains(target, ":"))
}
