package aiservice

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
)

// maxEventBytes bounds one event. Five places with their passages need about 50 KB.
const maxEventBytes = 2 << 20

// eventReader reads server-sent events: the fields event and data, and comments.
type eventReader struct {
	lines *bufio.Scanner
	// alive is called for every line, comments included.
	alive func()
}

func newEventReader(stream io.Reader, alive func()) *eventReader {
	lines := bufio.NewScanner(stream)
	lines.Buffer(nil, maxEventBytes)

	return &eventReader{lines: lines, alive: alive}
}

// next returns the next event, or io.EOF when the stream ended. An event that
// the end cut off is dropped, as the standard says.
func (r *eventReader) next() (string, []byte, error) {
	var (
		name string
		data []byte
		size int
	)

	for r.lines.Scan() {
		r.alive()

		line := bytes.TrimSuffix(r.lines.Bytes(), []byte("\r"))
		if len(line) == 0 {
			if name == "" && data == nil {
				continue
			}

			return name, data, nil
		}

		field, value, _ := bytes.Cut(line, []byte(":"))
		value = bytes.TrimPrefix(value, []byte(" "))

		switch string(field) {
		case "event":
			name = string(value)
		case "data":
			size += len(value)
			if size > maxEventBytes {
				return "", nil, fmt.Errorf("%w: event is too large", ErrMalformed)
			}

			if data != nil {
				data = append(data, '\n')
			}

			data = append(data, value...)
			if data == nil {
				data = []byte{}
			}
		}
	}

	if err := r.lines.Err(); err != nil {
		if errors.Is(err, bufio.ErrTooLong) {
			return "", nil, fmt.Errorf("%w: event is too large", ErrMalformed)
		}

		return "", nil, fmt.Errorf("read event: %w", err)
	}

	return "", nil, io.EOF
}
