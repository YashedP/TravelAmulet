import datetime

from google.protobuf import timestamp_pb2 as _timestamp_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Mapping as _Mapping
from typing import Any as _Any, ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class WikiEdit(_message.Message):
    __slots__ = ("event_id", "wiki", "type", "namespace", "title", "revision_id", "previous_revision_id", "length", "previous_length", "comment", "minor", "bot", "anonymous", "log_id", "log_type", "log_action", "log_target", "edited_at", "read_at", "feed_topic", "feed_offset")
    EVENT_ID_FIELD_NUMBER: _ClassVar[int]
    WIKI_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    NAMESPACE_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    REVISION_ID_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_REVISION_ID_FIELD_NUMBER: _ClassVar[int]
    LENGTH_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_LENGTH_FIELD_NUMBER: _ClassVar[int]
    COMMENT_FIELD_NUMBER: _ClassVar[int]
    MINOR_FIELD_NUMBER: _ClassVar[int]
    BOT_FIELD_NUMBER: _ClassVar[int]
    ANONYMOUS_FIELD_NUMBER: _ClassVar[int]
    LOG_ID_FIELD_NUMBER: _ClassVar[int]
    LOG_TYPE_FIELD_NUMBER: _ClassVar[int]
    LOG_ACTION_FIELD_NUMBER: _ClassVar[int]
    LOG_TARGET_FIELD_NUMBER: _ClassVar[int]
    EDITED_AT_FIELD_NUMBER: _ClassVar[int]
    READ_AT_FIELD_NUMBER: _ClassVar[int]
    FEED_TOPIC_FIELD_NUMBER: _ClassVar[int]
    FEED_OFFSET_FIELD_NUMBER: _ClassVar[int]
    event_id: str
    wiki: str
    type: str
    namespace: int
    title: str
    revision_id: int
    previous_revision_id: int
    length: int
    previous_length: int
    comment: str
    minor: bool
    bot: bool
    anonymous: bool
    log_id: int
    log_type: str
    log_action: str
    log_target: str
    edited_at: _timestamp_pb2.Timestamp
    read_at: _timestamp_pb2.Timestamp
    feed_topic: str
    feed_offset: int
    def __init__(self, event_id: _Optional[str] = ..., wiki: _Optional[str] = ..., type: _Optional[str] = ..., namespace: _Optional[int] = ..., title: _Optional[str] = ..., revision_id: _Optional[int] = ..., previous_revision_id: _Optional[int] = ..., length: _Optional[int] = ..., previous_length: _Optional[int] = ..., comment: _Optional[str] = ..., minor: _Optional[bool] = ..., bot: _Optional[bool] = ..., anonymous: _Optional[bool] = ..., log_id: _Optional[int] = ..., log_type: _Optional[str] = ..., log_action: _Optional[str] = ..., log_target: _Optional[str] = ..., edited_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ..., read_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ..., feed_topic: _Optional[str] = ..., feed_offset: _Optional[int] = ...) -> None: ...

class PageChange(_message.Message):
    __slots__ = ("kind", "change_key", "title", "new_title", "page_id", "revision_id", "previous_revision_id", "bytes_changed", "section", "note", "edited_at", "read_at", "bot")
    class Kind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        KIND_UNSPECIFIED: _ClassVar[PageChange.Kind]
        KIND_EDIT: _ClassVar[PageChange.Kind]
        KIND_MOVE: _ClassVar[PageChange.Kind]
        KIND_DELETE_OR_RESTORE: _ClassVar[PageChange.Kind]
        KIND_REFRESH: _ClassVar[PageChange.Kind]
    KIND_UNSPECIFIED: PageChange.Kind
    KIND_EDIT: PageChange.Kind
    KIND_MOVE: PageChange.Kind
    KIND_DELETE_OR_RESTORE: PageChange.Kind
    KIND_REFRESH: PageChange.Kind
    KIND_FIELD_NUMBER: _ClassVar[int]
    CHANGE_KEY_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    NEW_TITLE_FIELD_NUMBER: _ClassVar[int]
    PAGE_ID_FIELD_NUMBER: _ClassVar[int]
    REVISION_ID_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_REVISION_ID_FIELD_NUMBER: _ClassVar[int]
    BYTES_CHANGED_FIELD_NUMBER: _ClassVar[int]
    SECTION_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    EDITED_AT_FIELD_NUMBER: _ClassVar[int]
    READ_AT_FIELD_NUMBER: _ClassVar[int]
    BOT_FIELD_NUMBER: _ClassVar[int]
    kind: PageChange.Kind
    change_key: str
    title: str
    new_title: str
    page_id: int
    revision_id: int
    previous_revision_id: int
    bytes_changed: int
    section: str
    note: str
    edited_at: _timestamp_pb2.Timestamp
    read_at: _timestamp_pb2.Timestamp
    bot: bool
    def __init__(self, kind: _Optional[_Union[PageChange.Kind, str]] = ..., change_key: _Optional[str] = ..., title: _Optional[str] = ..., new_title: _Optional[str] = ..., page_id: _Optional[int] = ..., revision_id: _Optional[int] = ..., previous_revision_id: _Optional[int] = ..., bytes_changed: _Optional[int] = ..., section: _Optional[str] = ..., note: _Optional[str] = ..., edited_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ..., read_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ..., bot: _Optional[bool] = ...) -> None: ...

class EmbeddingRequest(_message.Message):
    __slots__ = ("reason", "page_id", "revision_id", "requested_at")
    class Reason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        REASON_UNSPECIFIED: _ClassVar[EmbeddingRequest.Reason]
        REASON_PAGE_CHANGED: _ClassVar[EmbeddingRequest.Reason]
        REASON_BACKFILL: _ClassVar[EmbeddingRequest.Reason]
        REASON_RECOMPUTE: _ClassVar[EmbeddingRequest.Reason]
    REASON_UNSPECIFIED: EmbeddingRequest.Reason
    REASON_PAGE_CHANGED: EmbeddingRequest.Reason
    REASON_BACKFILL: EmbeddingRequest.Reason
    REASON_RECOMPUTE: EmbeddingRequest.Reason
    REASON_FIELD_NUMBER: _ClassVar[int]
    PAGE_ID_FIELD_NUMBER: _ClassVar[int]
    REVISION_ID_FIELD_NUMBER: _ClassVar[int]
    REQUESTED_AT_FIELD_NUMBER: _ClassVar[int]
    reason: EmbeddingRequest.Reason
    page_id: int
    revision_id: int
    requested_at: _timestamp_pb2.Timestamp
    def __init__(self, reason: _Optional[_Union[EmbeddingRequest.Reason, str]] = ..., page_id: _Optional[int] = ..., revision_id: _Optional[int] = ..., requested_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ...) -> None: ...

class DeadLetter(_message.Message):
    __slots__ = ("topic", "partition", "offset", "key", "value", "error", "attempts", "failed_in", "failed_at", "headers")
    class HeadersEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    TOPIC_FIELD_NUMBER: _ClassVar[int]
    PARTITION_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    ATTEMPTS_FIELD_NUMBER: _ClassVar[int]
    FAILED_IN_FIELD_NUMBER: _ClassVar[int]
    FAILED_AT_FIELD_NUMBER: _ClassVar[int]
    HEADERS_FIELD_NUMBER: _ClassVar[int]
    topic: str
    partition: int
    offset: int
    key: bytes
    value: bytes
    error: str
    attempts: int
    failed_in: str
    failed_at: _timestamp_pb2.Timestamp
    headers: _containers.ScalarMap[str, str]
    def __init__(self, topic: _Optional[str] = ..., partition: _Optional[int] = ..., offset: _Optional[int] = ..., key: _Optional[bytes] = ..., value: _Optional[bytes] = ..., error: _Optional[str] = ..., attempts: _Optional[int] = ..., failed_in: _Optional[str] = ..., failed_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping[_Any, _Any]]] = ..., headers: _Optional[_Mapping[str, str]] = ...) -> None: ...
