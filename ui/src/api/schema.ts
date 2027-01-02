// Made by scripts/gen_api_types.py from the API of maruvan serve. Do not edit.

export interface AgainRequest {
  detection_ids: string[];
  /** As for one link. */
  tls_verify?: boolean;
}

export interface Batch {
  batch_id: string;
  state: "running" | "done";
  started_at: string;
  links: BatchLink[];
}

export interface BatchChoice {
  candidate_id: string;
  strategy_id: string;
  /** Those that the policy needs. */
  options: Record<string, unknown>;
}

export interface BatchChoices {
  recommended: BatchChoice | null;
  warc_only: BatchChoice | null;
}

export interface BatchLink {
  detection_id: string;
  url: string;
  line: number;
  state: "running" | "done" | "failed" | "cancelled";
  error: Failure | null;
  /** The document of the detection without what only its own page shows. */
  result: DetectionResult | null;
  /** None until it is done. */
  choices: BatchChoices | null;
  /** Made from this link here. */
  project: KnownProject | null;
  /** Projects that the storage has for the same address, by candidate_id. */
  known: Record<string, KnownProject>;
}

export interface BatchRequest {
  /** Links, one in a line. Empty lines and comments (#) are left out, and a link that is there twice is taken once. */
  text: string;
  /** As for one link. */
  tls_verify?: boolean;
}

export interface CancelRequest {
  /** Move what was saved to the trash instead of keeping it to go on later. */
  discard?: boolean;
}

export interface Capture {
  capture_id: string;
  project_id: string;
  job_id: string | null;
  status: "complete" | "partial" | "failed";
  strategy: string | null;
  started_at: string | null;
  finished_at: string | null;
  bytes: number;
  /** stats of maruvan.json: entities, errors, … */
  stats: Record<string, unknown>;
  /** coverage of maruvan.json: complete, skipped, … */
  coverage: Record<string, unknown>;
  integrity: Integrity | null;
  /** How many objects are not as the captures before had them; all are new in the first capture. None: not compared yet, or damaged. */
  changes: DiffCounts | null;
  /** incremental: it has only what is new or changed, and needs the captures before it for the rest (FR-VER-02). None: the capture does not say. */
  mode: "full" | "incremental" | null;
  /** Of an incremental capture: the one it goes on from. */
  parent_capture_id: string | null;
}

export interface CaptureDetail {
  capture_id: string;
  project_id: string;
  job_id: string | null;
  status: "complete" | "partial" | "failed";
  strategy: string | null;
  started_at: string | null;
  finished_at: string | null;
  bytes: number;
  /** stats of maruvan.json: entities, errors, … */
  stats: Record<string, unknown>;
  /** coverage of maruvan.json: complete, skipped, … */
  coverage: Record<string, unknown>;
  integrity: Integrity | null;
  /** How many objects are not as the captures before had them; all are new in the first capture. None: not compared yet, or damaged. */
  changes: DiffCounts | null;
  /** incremental: it has only what is new or changed, and needs the captures before it for the rest (FR-VER-02). None: the capture does not say. */
  mode: "full" | "incremental" | null;
  /** Of an incremental capture: the one it goes on from. */
  parent_capture_id: string | null;
  project: string;
  project_title: string;
  collection: string;
  url: string | null;
  /** The folder of the package on this computer. */
  folder: string;
  files: number;
  manifest_sha256: string;
  /** maruvan.json without its list of files. */
  manifest: Record<string, unknown>;
  citation: Citation;
  /** Why it may hold personal data of other people (FR-EXP-08): it was made with a login, or it is an import of a personal archive. */
  personal_data: ("credentials" | "import")[];
}

export interface CaptureDiff {
  project_id: string;
  earlier: DiffSide;
  later: DiffSide;
  counts: DiffCounts;
  kinds: Record<string, DiffCounts>;
  /** How many fit the filters. */
  total: number;
  items: DiffItem[];
  next_cursor: string | null;
  /** Damaged captures in between, which take no part. */
  damaged: number;
  /** Pages that a browser recorded, whether something differs or not. Only the first page of the list has them. */
  screenshots: PagePictures[];
}

export interface CaptureState {
  at: DiffSide;
  counts: StateCounts;
  kinds: Record<string, StateCounts>;
  /** How many fit the filters. */
  total: number;
  items: StateItem[];
  next_cursor: string | null;
  /** Damaged captures up to this one, which take no part. */
  damaged: number;
}

export interface Citation {
  text: string;
  bibtex: string;
  csl: Record<string, unknown>;
}

export interface Collection {
  name: string;
  projects: number;
}

export interface Collections {
  collections: Collection[];
}

export interface Comment {
  id: string;
  /** The comment in all captures. */
  objects: ObjectName[];
  author: string | null;
  /** Of the one whose video it is. */
  by_owner: boolean;
  pinned: boolean;
  likes: number | null;
  url: string | null;
  created_at: string | null;
  depth: number;
  /** Who wrote the comment that it answers. */
  answers: string | null;
  nodes: FileNode[];
  /** The capture that has the text, when it is not here. */
  away: string | null;
}

export interface Comments {
  total: number;
  offset: number;
  comments: Comment[];
}

export interface DetectRequest {
  url: string;
  /** False: detect again without the check when the certificate fails it. */
  tls_verify?: boolean;
}

export interface Detection {
  detection_id: string;
  url: string;
  state: "running" | "done" | "failed" | "cancelled";
  started_at: string;
  error: Failure | null;
  /** A document of the schema urn:maruvan:schema:detection:1.0. */
  result: DetectionResult | null;
  /** By candidate_id. */
  drafts: Record<string, Draft>;
}

export interface DiffAttachment {
  kind: string;
  native_id: string;
  title: string | null;
}

export interface DiffAttachments {
  added: DiffAttachment[];
  removed: DiffAttachment[];
}

export interface DiffCounts {
  new: number;
  changed: number;
  gone: number;
  returned: number;
  /** Not there, but the next capture decides if it is gone. */
  missing: number;
}

export interface DiffFile {
  size: number | null;
  sha256: string;
}

export interface DiffItem {
  /** Where the text differs, each place with a few words around it. */
  places: DiffRun[][];
  /** There is more than this. */
  cut: boolean;
  change: "new" | "changed" | "gone" | "returned" | "missing";
  kind: string;
  native_id: string;
  url: string | null;
  title: string | null;
  /** The beginning of the text of what has no title. */
  snippet: string | null;
  created_at: string | null;
  /** None: there was none, or nobody saved it. */
  before: DiffVersion | null;
  after: DiffVersion | null;
  /** What differs between the two versions. */
  fields: ("title" | "text" | "content" | "attachments")[];
  attachments: DiffAttachments | null;
}

export interface DiffRun {
  op: "same" | "removed" | "added";
  text: string;
}

export interface DiffSide {
  capture_id: string;
  started_at: string | null;
  status: string | null;
  strategy: string | null;
  /** It says what it checked. What is gone can be known only from such a capture. */
  checked: boolean;
}

export interface DiffText {
  /** Where the text differs, each place with a few words around it. */
  places: DiffRun[][];
  /** There is more than this. */
  cut: boolean;
}

export interface DiffVersion {
  capture_id: string;
  /** None: the capture that has it is not here. */
  entity_id: string | null;
  title: string | null;
  file: DiffFile | null;
  /** The capture that has it is in the storage. */
  available: boolean;
}

export interface Draft {
  name: string;
  title: string;
  description: string;
}

export interface ErrorDocument {
  error: Failure;
}

export interface Facet {
  /** How many values there are; the list has the first of them. */
  total: number;
  values: FacetValue[];
}

export interface FacetValue {
  /** What the parameter of the same name takes. */
  value: string;
  /** The title of a project. */
  title: string | null;
  count: number;
}

export interface Failure {
  /** What went wrong, for the pages to say in the language of the user: the error class of a job, or not_found, invalid_request, unauthorized, project_exists, job_open, file_changed, busy, unknown_file, empty_file, bad_list, no_links, bad_file, no_space, too_many_files. */
  code: string;
  /** The details, in English. */
  message: string;
  /** The exit code of the CLI for the same error. */
  exit_code: number | null;
  problems: Problem[];
  /** project_exists: project_id, name, collection and free_name; job_open: job_id. */
  details: Record<string, unknown>;
}

export interface FeedAbout {
  id: string | null;
  title: string | null;
  username: string | null;
  url: string | null;
  verified: boolean;
  description: FeedBlock[];
  subscribers: number | null;
  /** When the subscribers were counted. */
  captured_at: string | null;
  avatar: string | null;
  messages: number;
  comments: number;
  first_day: string | null;
  last_day: string | null;
  /** Messages by what can be filtered for. */
  counts: Record<string, number>;
  /** Saved media by kind. */
  media: Record<string, number>;
}

export interface FeedBlock {
  kind: "text" | "quote" | "code";
  runs: FeedRun[];
}

export interface FeedDay {
  day: string;
  items: number;
}

export interface FeedDays {
  days: FeedDay[];
}

export interface FeedForward {
  name: string | null;
  url: string | null;
  item: string | null;
}

export interface FeedGallery {
  total: number;
  offset: number;
  media: FeedPicture[];
}

export interface FeedItem {
  id: string;
  kind: "message" | "comment";
  /** More than one for an album. */
  messages: string[];
  /** The same messages in all captures. */
  objects: ObjectName[];
  url: string | null;
  created_at: string | null;
  edited: boolean;
  edited_at: string | null;
  author: string | null;
  text: FeedBlock[];
  media: FeedMedia[];
  reply: FeedReply | null;
  forwarded: FeedForward | null;
  link: FeedLink | null;
  poll: FeedPoll | null;
  /** What happened, for a message that the source made itself; empty when the text says it. */
  service: string | null;
  pinned: boolean;
  views: number | null;
  forwards: number | null;
  reactions: FeedReaction[];
  /** How many of them were saved. */
  comments: number;
}

export interface FeedLink {
  url: string | null;
  site: string | null;
  title: string | null;
  description: string | null;
  image: string | null;
  item: string | null;
}

export interface FeedMedia {
  id: string | null;
  /** Of the saved file, on an origin of its own. */
  url: string | null;
  kind: "photo" | "video" | "audio" | "document" | "sticker" | "other";
  /** As the source names it, such as voice. */
  type: string;
  /** cut: only the beginning was saved; lost: the file is gone from the capture; missing: it was not saved. */
  state: "saved" | "cut" | "lost" | "missing";
  reason: string | null;
  name: string | null;
  /** The file runs something when it is opened. */
  program: boolean;
  /** Latitude and longitude. */
  place: number[] | null;
  mime: string | null;
  size: number | null;
  duration: number | null;
}

export interface FeedPage {
  /** Of the messages that the filter leaves. */
  total: number;
  offset: number;
  items: FeedItem[];
}

export interface FeedPicture {
  item: string;
  created_at: string | null;
  media: FeedMedia;
}

export interface FeedPlace {
  item: string;
  /** The message it is a comment to. */
  thread: string | null;
  /** None: the filter leaves it out. */
  offset: number | null;
}

export interface FeedPoll {
  question: string;
  options: FeedPollOption[];
  votes: number | null;
}

export interface FeedPollOption {
  text: string;
  votes: number | null;
  /** Per cent. */
  share: number | null;
}

export interface FeedReaction {
  /** Empty for the emoji that a channel made itself. */
  name: string;
  count: number;
}

export interface FeedReply {
  /** None: the capture does not have the message. */
  item: string | null;
  url: string | null;
  author: string | null;
  text: string | null;
  /** What was in it besides text. */
  kind: "photo" | "video" | "audio" | "document" | "sticker" | "other" | null;
}

export interface FeedRun {
  text: string;
  marks: ("bold" | "italic" | "underline" | "strike" | "code" | "found")[];
  href: string | null;
  /** The message of this capture that the link opens. */
  item: string | null;
}

export interface FileChecksum {
  name: string;
  value: string;
}

export interface FileContent {
  kind: "text" | "markdown" | "table";
  encoding: string;
  /** Only the beginning is here. */
  cut: boolean;
  /** Bytes of the file that were read. */
  size: number;
  text: string | null;
  nodes: FileNode[];
  rows: string[][];
}

export interface FileDetail {
  id: string;
  /** The file in all captures; empty for what the source does not name. */
  objects: ObjectName[];
  name: string;
  type: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other";
  mime: string | null;
  /** Of a folder: of all saved files in it. */
  size: number | null;
  /** The last change, or the only date the source gives. */
  date: string | null;
  /** Of a folder: the folders right in it. */
  folders: number | null;
  /** Of a folder: the files in it, at any depth. */
  files: number | null;
  /** lost: the file is gone from the capture; record: its content is in a WARC file and is taken from there; missing: it was not saved; extra: the package has it and its manifest does not; away: it did not change since the capture that has it, and that one is not in the storage. None for a folder, unless it was not read. */
  state: "saved" | "lost" | "record" | "missing" | "extra" | "away" | null;
  /** The earlier capture that has the content of a file that did not change since; None: it is in this one. */
  held_by: string | null;
  reason: string | null;
  /** The checksum is not the one that the source gave. */
  differs: boolean;
  /** Of the name of the file, as pdf; a title may not have it. */
  ending: string;
  /** The file runs something when it is opened. */
  program: boolean;
  /** A browser can draw it. */
  picture: boolean;
  /** The folders it is in, for the results of a search. */
  path: FilePlace[];
  /** What a file of the package is for, as warc or log. */
  role: string | null;
  /** Of the saved file, on an origin of its own; ?download saves it. */
  file_url: string | null;
  /** Of the original. */
  url: string | null;
  description: string | null;
  author: string | null;
  created_at: string | null;
  edited_at: string | null;
  /** The path at the source. */
  address: string | null;
  /** What the source said. */
  listed_size: number | null;
  /** The path in the package. */
  saved_as: string | null;
  sha256: string | null;
  /** The post of a site that the file belongs to. */
  owner: FileOwner | null;
  source_checksums: FileChecksum[];
  /** None: nothing to compare with. */
  match: boolean | null;
  /** records and log: a WARC file and the job log, in the package only. */
  preview: "image" | "video" | "audio" | "pdf" | "markdown" | "table" | "text" | "records" | "log" | "none";
  /** The WARC record that it was made from. */
  record: RecordPlace | null;
  /** Of a file of the package: its schema. */
  format: string | null;
  /** Other forms of the same document. */
  others: FileEntry[];
  /** In the list of its folder. */
  place: number | null;
  previous: FilePlace | null;
  next: FilePlace | null;
  /** Everything the capture knows of it. */
  entity: Record<string, unknown>;
}

export interface FileEntry {
  id: string;
  /** The file in all captures; empty for what the source does not name. */
  objects: ObjectName[];
  name: string;
  type: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other";
  mime: string | null;
  /** Of a folder: of all saved files in it. */
  size: number | null;
  /** The last change, or the only date the source gives. */
  date: string | null;
  /** Of a folder: the folders right in it. */
  folders: number | null;
  /** Of a folder: the files in it, at any depth. */
  files: number | null;
  /** lost: the file is gone from the capture; record: its content is in a WARC file and is taken from there; missing: it was not saved; extra: the package has it and its manifest does not; away: it did not change since the capture that has it, and that one is not in the storage. None for a folder, unless it was not read. */
  state: "saved" | "lost" | "record" | "missing" | "extra" | "away" | null;
  /** The earlier capture that has the content of a file that did not change since; None: it is in this one. */
  held_by: string | null;
  reason: string | null;
  /** The checksum is not the one that the source gave. */
  differs: boolean;
  /** Of the name of the file, as pdf; a title may not have it. */
  ending: string;
  /** The file runs something when it is opened. */
  program: boolean;
  /** A browser can draw it. */
  picture: boolean;
  /** The folders it is in, for the results of a search. */
  path: FilePlace[];
  /** What a file of the package is for, as warc or log. */
  role: string | null;
  /** Of the saved file, on an origin of its own; ?download saves it. */
  file_url: string | null;
}

export interface FileFolder {
  id: string;
  name: string;
  folders: number;
}

export interface FileFolders {
  /** More than are listed, for a very wide folder. */
  total: number;
  folders: FileFolder[];
}

export interface FileList {
  total: number;
  offset: number;
  entries: FileEntry[];
}

export interface FileNode {
  kind: "text" | "heading" | "code" | "quote" | "list" | "item" | "table" | "row" | "cell" | "caption" | "image" | "video" | "audio" | "rule";
  runs: FeedRun[];
  children: FileNode[];
  level: number;
  ordered: boolean;
  start: number;
  header: boolean;
  /** How many of them a cell takes. */
  columns: number;
  rows: number;
  /** Of a picture, a film or a sound. */
  item: string | null;
  file_url: string | null;
}

export interface FileOwner {
  id: string;
  kind: "post" | "page";
  name: string | null;
}

export interface FilePlace {
  id: string;
  name: string;
}

export interface FilesAbout {
  /** The only folder or file at the top, if there is one. */
  start: string | null;
  folders: number;
  files: number;
  saved: number;
  bytes: number;
  /** Files whose checksum is not the one of the source. */
  differ: number;
  /** Files that an earlier capture has, because they did not change. */
  unchanged: number;
  /** How many of them are in captures that are not in the storage. */
  away: FilesAway[];
  /** How many files of each type there are. */
  types: Record<string, number>;
}

export interface FilesAway {
  capture_id: string;
  files: number;
}

export interface Import {
  import_id: string;
  state: "running" | "done";
  items: ImportItem[];
}

export interface ImportItem {
  /** The files. */
  names: string[];
  kind: "archive" | "package";
  state: "waiting" | "running" | "done" | "failed" | "cancelled";
  /** Of a package. */
  phase: "copying" | "checking" | null;
  /** Bytes of the phase. */
  done: number;
  total: number;
  error: Failure | null;
  project: KnownProject | null;
  new_project: boolean;
  /** The storage had this capture already. */
  present: boolean;
  /** Of a package. */
  capture_id: string | null;
  /** The capture that reads the web archives. */
  job_id: string | null;
  /** In English. */
  warnings: string[];
}

export interface ImportRequest {
  /** At most 500. */
  upload_ids: string[];
  /** All web archives as one project: the files of one crawl. Otherwise each of them is a project. */
  together?: boolean;
}

export interface Integrity {
  checked_at: string;
  valid: boolean;
  problems: number;
  first_problems: (Record<string, unknown>)[];
}

export interface Job {
  job_id: string;
  kind: "capture" | "verify";
  /** Who asked for it: run, queue, mcp, schedule, verify. */
  origin: string;
  state: string;
  /** The user asked to stop a running job, and it did not stop yet. */
  stopping: "pause" | "discard" | "cancel" | null;
  project_id: string | null;
  /** The name of the project. */
  project: string | null;
  project_title: string | null;
  collection: string | null;
  attempts: number;
  exit_code: number | null;
  message: string | null;
  /** class, for the pages to name, and message. */
  error: Record<string, unknown> | null;
  progress: JobProgress | null;
  capture_id: string | null;
  /** Only what is new or changed was asked for. */
  incremental: boolean;
  created_at: string;
  /** Until when a queued job waits. */
  not_before: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobDetail {
  job: Job;
  events: JobEvent[];
  /** Only for a job that waits because it reached a limit. */
  limit: JobLimit | null;
  /** With `saved`: the size of the unfinished capture, which a cancel with `discard` moves to the trash. */
  saved_bytes: number | null;
}

export interface JobEvent {
  seq: number;
  job_id: string;
  ts: string;
  event: string;
  level: string | null;
  message: string | null;
  data: Record<string, unknown>;
}

export interface JobLimit {
  /** The option of the strategy, such as max_pages. */
  option: string;
  kind: "count" | "bytes" | "duration";
  /** Its value now: a number, bytes, or a duration such as 12h. */
  value: number | string | null;
}

export interface JobProgress {
  phase: string | null;
  done: number | null;
  total: number | null;
  bytes: number | null;
  current: string | null;
  message: string | null;
}

export interface Jobs {
  jobs: Job[];
  next_cursor: string | null;
}

export interface Keep {
  /** false: the project has no rules, so all captures stay. */
  own: boolean;
  last: number | null;
  daily: number | "all" | null;
  weekly: number | "all" | null;
  monthly: number | "all" | null;
  yearly: number | "all" | null;
  only_copies: boolean;
  /** Of a project with rules. */
  captures: KeptCapture[];
  /** The size of those that go. */
  bytes: number;
  /** Why none goes now, whatever the rules say. */
  blocked: string | null;
}

export interface KeepRequest {
  /** The last captures, this many. */
  last?: number | null;
  /** The last capture of a day, for so many days that have one, or all. */
  daily?: number | "all" | null;
  weekly?: number | "all" | null;
  monthly?: number | "all" | null;
  yearly?: number | "all" | null;
  /** A capture that has the last copy of something stays too. */
  only_copies?: boolean;
}

export interface KeptCapture {
  capture_id: string;
  /** It goes to the trash after the next capture. */
  goes: boolean;
  /** Why it stays: the names of the rules, or only_copies, annotated, proof (it alone says what is gone) or needed (an incremental capture stands on it). */
  reasons: string[];
  /** With only_copies and proof: of how many objects. */
  objects: number;
}

export interface KnownProject {
  project_id: string;
  title: string;
}

export interface LatestCapture {
  capture_id: string;
  status: string;
  finished_at: string | null;
}

export interface LogEvent {
  seq: number;
  ts: string | null;
  event: string;
  level: string | null;
  message: string | null;
  data: Record<string, unknown>;
}

export interface Mark {
  /** At the time of the last capture. missing: not there, but the next capture decides if it is gone. */
  state: "there" | "missing" | "gone";
  /** When the capture with its last version was made. None: it was never changed. */
  changed_at: string | null;
  /** When the first capture that did not find it was made; it may have been deleted at any time since the one before. */
  deleted_detected_at: string | null;
  /** How often it was found changed, gone, back or missing. */
  turns: number;
}

export interface Marks {
  /** In the order of the objects; None for one that no capture knows. */
  marks: (Mark | null)[];
}

export interface MarksRequest {
  objects: ObjectName[];
}

export interface Notification {
  /** null: a capture with changes that the rules do not name. */
  notification_id: string | null;
  kind: "changes" | "failed" | "damaged";
  at: string;
  /** Of failed: when the first of these runs failed. */
  since: string;
  read: boolean;
  project_id: string;
  /** The name of the project. */
  project: string;
  collection: string;
  title: string;
  /** null too when the capture was deleted since. */
  capture_id: string | null;
  /** The capture that it was compared with. */
  before: string | null;
  changes: DiffCounts | null;
  /** How many of the changed objects count by the share of their text; null: all. */
  counted: number | null;
  job_id: string | null;
  /** Of failed: failed or awaiting_input. */
  state: string | null;
  /** Why it failed, or what is damaged, in English. */
  message: string | null;
  /** How many runs in a row failed. */
  times: number;
}

export interface Notifications {
  /** The newest first. */
  notifications: Notification[];
  /** Of the whole storage. */
  unread: number;
  next_cursor: string | null;
}

export interface NotifyRules {
  new: number | null;
  changed: number | null;
  gone: number | null;
  text: number | null;
  failed: boolean;
  /** false: it has no rules, so it tells of everything when it has a schedule, and of nothing without one. */
  own: boolean;
}

export interface NotifyRulesRequest {
  /** From so many new objects on. */
  new?: number | null;
  changed?: number | null;
  gone?: number | null;
  /** An object of which only the text changed counts from this share of its words on, in percent. */
  text?: number | null;
  /** Whether a scheduled run that fails is told. */
  failed?: boolean;
}

export interface ObjectEvent {
  /** Where the text differs, each place with a few words around it. */
  places: DiffRun[][];
  /** There is more than this. */
  cut: boolean;
  /** seen: it was there, but only this capture could say so, or save it. */
  event: "new" | "changed" | "gone" | "returned" | "missing" | "seen";
  capture_id: string;
  started_at: string | null;
  /** None: this capture saved no other version. */
  version: DiffVersion | null;
  /** What differs from the version before it. */
  fields: ("title" | "text" | "content" | "attachments")[];
  attachments: DiffAttachments | null;
}

export interface ObjectHistory {
  kind: string;
  native_id: string;
  state: "there" | "missing" | "gone";
  url: string | null;
  title: string | null;
  /** The beginning of the text of what has no title. */
  snippet: string | null;
  created_at: string | null;
  first_seen_at: string | null;
  changed_at: string | null;
  deleted_detected_at: string | null;
  last_seen_at: string | null;
  /** The newest first. */
  events: ObjectEvent[];
  /** Damaged captures, which take no part. */
  damaged: number;
}

export interface ObjectName {
  kind: string;
  native_id: string;
}

export interface OpenJob {
  job_id: string;
  state: string;
}

export interface PackageAbout {
  /** The only folder or file at the top, if there is one. */
  start: string | null;
  folders: number;
  files: number;
  saved: number;
  bytes: number;
  /** Files whose checksum is not the one of the source. */
  differ: number;
  /** Files that an earlier capture has, because they did not change. */
  unchanged: number;
  /** How many of them are in captures that are not in the storage. */
  away: FilesAway[];
  /** How many files of each type there are. */
  types: Record<string, number>;
  /** The manifest, the project file and the job log. */
  main: PackageMain[];
}

export interface PackageLog {
  total: number;
  offset: number;
  counts: Record<string, number>;
  events: LogEvent[];
}

export interface PackageMain {
  id: string;
  name: string;
  role: string;
}

export interface PagePictures {
  /** The address that was asked for. */
  url: string | null;
  title: string | null;
  /** Both files are the same. */
  same: boolean;
  before: Picture | null;
  after: Picture | null;
}

export interface Picture {
  file_url: string;
  width: number;
  height: number;
  /** It shows the page down to its end. */
  whole: boolean;
}

export interface PostDetail {
  id: string;
  /** The post in all captures. */
  objects: ObjectName[];
  kind: "post" | "page";
  title: string | null;
  /** The title with the words that were found. */
  title_runs: FeedRun[];
  url: string | null;
  created_at: string | null;
  author: PostTerm | null;
  categories: PostTerm[];
  tags: PostTerm[];
  summary: FeedRun[];
  picture: PostPicture | null;
  comments: number;
  /** Behind a password: its text was not given. */
  protected: boolean;
  /** Of a page: how many pages it is in. */
  depth: number;
  /** The pages it is in; in a list, for a search. */
  path: PostTitle[];
  edited_at: string | null;
  nodes: FileNode[];
  /** Only the beginning of the text is here. */
  cut: boolean;
  /** The capture that has the text, when it is not here. */
  away: string | null;
  /** Its page as it looked (FR-VIEW-42). */
  web: PostWebCopy | null;
  /** The pages right inside this one. */
  inside: PostTitle[];
  /** In the list that the filter leaves. */
  place: number;
  previous: PostTitle | null;
  next: PostTitle | null;
  /** What else the capture knows of it. */
  entity: Record<string, unknown>;
}

export interface PostEntry {
  id: string;
  /** The post in all captures. */
  objects: ObjectName[];
  kind: "post" | "page";
  title: string | null;
  /** The title with the words that were found. */
  title_runs: FeedRun[];
  url: string | null;
  created_at: string | null;
  author: PostTerm | null;
  categories: PostTerm[];
  tags: PostTerm[];
  summary: FeedRun[];
  picture: PostPicture | null;
  comments: number;
  /** Behind a password: its text was not given. */
  protected: boolean;
  /** Of a page: how many pages it is in. */
  depth: number;
  /** The pages it is in; in a list, for a search. */
  path: PostTitle[];
}

export interface PostList {
  total: number;
  offset: number;
  posts: PostEntry[];
}

export interface PostPicture {
  id: string;
  /** Of the saved file, on an origin of its own. */
  url: string;
}

export interface PostPlace {
  kind: "post" | "page" | "media";
  item: string;
  /** The place of a comment among those of the post. */
  comment: number | null;
}

export interface PostTerm {
  id: string;
  name: string;
}

export interface PostTermCount {
  id: string;
  name: string;
  /** How many categories it is in. */
  depth: number;
  posts: number;
}

export interface PostTerms {
  total: number;
  /** All of them in their order, or, when there are more than asked for or words are given, those with most posts. */
  terms: PostTermCount[];
  chosen: PostTermCount | null;
}

export interface PostTitle {
  id: string;
  title: string | null;
}

export interface PostWebCopy {
  /** Of an incremental capture it may be an earlier one. */
  capture: string;
  /** The address of the page in the web copy. */
  url: string;
}

export interface PostsAbout {
  posts: number;
  pages: number;
  media: number;
  comments: number;
  first_day: string | null;
  last_day: string | null;
  /** How many of them have posts. */
  terms: Record<string, number>;
}

export interface Preferences {
  language: "en" | "ru" | "hy" | "fr" | "de";
  theme: "system" | "light" | "dark";
}

export interface PreferencesRequest {
  language?: "en" | "ru" | "hy" | "fr" | "de" | null;
  theme?: "system" | "light" | "dark" | null;
}

export interface Problem {
  path: string;
  message: string;
  severity: "error" | "warning";
  /** Where it is in the project file, from 1. */
  line: number | null;
  column: number | null;
}

export interface Project {
  project_id: string;
  collection: string;
  name: string;
  title: string;
  url: string | null;
  resource_type: string | null;
  strategy: string | null;
  last_capture_at: string | null;
}

export interface ProjectChange {
  /** null takes a field out. */
  change: Record<string, unknown>;
  /** That of the file which the change was made from. */
  sha256: string;
}

export interface ProjectCreated {
  project: Project;
  /** Warnings about the project file. */
  problems: Problem[];
  job: Job | null;
  /** The project is stored, but its capture could not be queued. */
  run_error: Failure | null;
}

export interface ProjectDetail {
  project_id: string;
  collection: string;
  name: string;
  title: string;
  url: string | null;
  resource_type: string | null;
  strategy: string | null;
  last_capture_at: string | null;
  description: string | null;
  scope: string | null;
  options: Record<string, unknown>;
  limits: Record<string, unknown>;
  folder: string;
  captures: Capture[];
  unfinished: UnfinishedCapture | null;
  job: Job | null;
  /** The name of the file that was dropped on the page and is imported already, so the project cannot be saved again. Empty for several files. */
  dropped: string | null;
}

export interface ProjectItem {
  project_id: string;
  collection: string;
  name: string;
  title: string;
  url: string | null;
  resource_type: string | null;
  strategy: string | null;
  last_capture_at: string | null;
  captures: number;
  /** The size of all its captures. */
  bytes: number;
  latest: LatestCapture | null;
  /** Its job that waits, runs or needs the user. */
  job: OpenJob | null;
}

export interface ProjectRequest {
  detection_id: string;
  candidate_id: string;
  strategy_id: string;
  /** With a template and without this field: those of the template. */
  options?: Record<string, unknown>;
  /** A name of GET /templates; the project gets its sections. */
  template?: string | null;
  name?: string | null;
  title?: string | null;
  description?: string | null;
  /** Empty: the common one. Without it: that of the template. */
  collection?: string | null;
  /** The language of a title and a description that are not given. */
  language?: "en" | "ru" | "hy" | "fr" | "de" | null;
  /** Save it now. */
  run?: boolean;
  /** A name that is taken gets a number (-2, -3) and is not refused. */
  free_name?: boolean;
}

export interface ProjectText {
  text: string;
  /** Of this text. A change names the one it was made from. */
  sha256: string;
  /** What the file says, as JSON; null when it cannot be read as a project. */
  project: Record<string, unknown> | null;
  /** Warnings, and the errors of a broken file. */
  problems: Problem[];
}

export interface ProjectTextRequest {
  text: string;
  /** That of the file which the text was made from. */
  sha256: string;
}

export interface Projects {
  projects: ProjectItem[];
  next_cursor: string | null;
}

export interface ReadRequest {
  /** null: all of them. */
  ids?: string[] | null;
}

export interface RecordDetail {
  record: string;
  /** Its place in the file, in bytes. */
  offset: number;
  type: string;
  url: string | null;
  /** The url, if it can be a link. */
  address: string | null;
  /** Of a request. */
  method: string | null;
  /** Of an HTTP answer. */
  status: number | null;
  mime: string | null;
  /** Of the content, without the headers. */
  size: number;
  date: string | null;
  headers: RecordHeader[];
  http_line: string | null;
  http_headers: RecordHeader[];
  /** For the content as a file. */
  name: string;
  /** The file runs something when it is opened. */
  program: boolean;
  preview: "image" | "video" | "audio" | "pdf" | "markdown" | "table" | "text" | "records" | "log" | "none";
  /** Of the content; None when there is none. */
  file_url: string | null;
  /** The file of the package that has the content. */
  stored_at: string | null;
  same_as: RecordSame | null;
  /** Those that go with it, as a request. */
  related: RecordEntry[];
  /** In the list. */
  place: number;
  previous: RecordEntry | null;
  next: RecordEntry | null;
}

export interface RecordEntry {
  record: string;
  /** Its place in the file, in bytes. */
  offset: number;
  type: string;
  url: string | null;
  /** The url, if it can be a link. */
  address: string | null;
  /** Of a request. */
  method: string | null;
  /** Of an HTTP answer. */
  status: number | null;
  mime: string | null;
  /** Of the content, without the headers. */
  size: number;
  date: string | null;
}

export interface RecordHeader {
  name: string;
  value: string;
}

export interface RecordList {
  total: number;
  offset: number;
  /** How many records of each type the file has. */
  types: Record<string, number>;
  /** The file could not be read to its end. */
  damaged: boolean;
  records: RecordEntry[];
}

export interface RecordPlace {
  file: string;
  record: string;
}

export interface RecordSame {
  url: string;
  date: string | null;
  /** None: it is not in this file. */
  record: RecordEntry | null;
}

export interface ResumeRequest {
  /** A higher value of the limit the job stopped at. */
  limit?: number | string | null;
}

export interface RunRequest {
  /** Start again instead of going on with an interrupted capture. */
  fresh?: boolean;
  /** Save only what is new or changed since the last capture, for a strategy with the capability incremental. Such a capture needs the ones before it (FR-VER-02). */
  incremental?: boolean;
}

export interface Schedule {
  project_id: string;
  /** The name of the project. */
  project: string;
  collection: string;
  title: string;
  /** null: it runs only on request. */
  schedule: ScheduleSection | null;
  paused: boolean;
  /** Why it cannot run, in English. */
  problem: string | null;
  next_run_at: string | null;
  /** When the last run by the schedule was due. */
  last_run_at: string | null;
  last_job_id: string | null;
  /** Why the last run that was due did not start, in English. */
  note: string | null;
}

export interface ScheduleRequest {
  /** 30m, 6h, 1d, 2w or 1mo. */
  every?: string | null;
  /** Five fields of crontab, in local time. */
  cron?: string | null;
  mode?: "full" | "incremental" | null;
  /** A full capture after this many incremental ones. */
  full_after?: number | null;
  /** When a run may start. */
  window?: ScheduleWindow | null;
  /** false: runs missed while the computer was off are left out. */
  catch_up?: boolean | null;
}

export interface ScheduleSection {
  every: string | null;
  cron: string | null;
  mode: string | null;
  full_after: number | null;
  /** start and end, HH:MM. */
  window: Record<string, string> | null;
  catch_up: boolean | null;
}

export interface ScheduleWindow {
  /** HH:MM, in the local time of the computer that runs Maruvan. */
  start: string;
  end: string;
}

export interface Schedules {
  /** The next to run first. */
  schedules: Schedule[];
}

export interface SearchFacets {
  collection: Facet;
  project: Facet;
  kind: Facet;
  platform: Facet;
  type: Facet;
  author: Facet;
  year: Facet;
}

export interface SearchPage {
  total: number;
  results: SearchResult[];
  /** Only with the first page. */
  facets: SearchFacets | null;
  next_cursor: string | null;
  /** Captures that the search does not know yet. */
  pending: number;
  /** Saved documents that it knows by name only: their text is not read yet. */
  unread_documents: number;
}

export interface SearchResult {
  entity_id: string;
  /** The latest capture that has what was found. */
  capture_id: string;
  /** In how many captures it was found. */
  captures: number;
  collection: string;
  project_id: string | null;
  project_title: string;
  kind: string;
  /** What a file is: image, pdf, table and so on. */
  type: string | null;
  platform: string | null;
  title_runs: FeedRun[];
  /** The text around the words that were found. */
  runs: FeedRun[];
  /** The page of a PDF that this text is on. */
  page: number | null;
  author: string | null;
  created_at: string | null;
  url: string | null;
}

export interface Session {
  /** For the header Authorization: Bearer of every other request. */
  token: string;
}

export interface SessionRequest {
  /** The code after #code= in the address the browser was given. */
  code: string;
}

export interface Started {
  job: Job;
}

export interface StateCounts {
  there: number;
  missing: number;
  gone: number;
}

export interface StateItem {
  kind: string;
  native_id: string;
  state: "there" | "missing" | "gone";
  url: string | null;
  title: string | null;
  /** The beginning of the text of what has no title. */
  snippet: string | null;
  created_at: string | null;
  first_seen_at: string | null;
  changed_at: string | null;
  deleted_detected_at: string | null;
  /** The last one that was saved by then. */
  version: DiffVersion | null;
}

export interface Status {
  version: string;
  /** What the user chose, else the language of the computer. */
  language: "en" | "ru" | "hy" | "fr" | "de";
  theme: "system" | "light" | "dark";
  storage: StorageStatus;
  /** ReplayWeb.page is installed: saved sites can be replayed. */
  replay: boolean;
  /** Captures that run at the same time. */
  workers: number;
  /** False while the queue is not worked on. */
  worker_running: boolean;
  /** The longest time a detection takes, about. */
  detect_timeout_s: number;
  /** Captures whose last integrity check failed. */
  damaged: string[];
}

export interface StorageStatus {
  path: string;
  available: boolean;
  /** Why the storage cannot be used now. */
  message: string | null;
  /** Free bytes on its disk. */
  free: number | null;
  total: number | null;
  /** Captures pause until there is more free space (FR-JOB-09). */
  low: boolean;
}

export interface StorageUsage {
  state: "none" | "counting" | "ready" | "failed";
  /** Files counted so far. */
  files_seen: number;
  error: Failure | null;
  /** The last count, also while a new one runs. */
  usage: Usage | null;
}

export interface Strategies {
  strategies: Strategy[];
}

export interface Strategy {
  id: string;
  version: string;
  title: Record<string, string>;
  description: Record<string, string>;
  pros: Record<string, string[]>;
  cons: Record<string, string[]>;
  resource_types: string[];
  capabilities: string[];
  experimental: boolean;
  available: boolean;
  unavailable_reason: string | null;
  options_schema: Record<string, unknown>;
}

export interface Template {
  name: string;
  /** By language. */
  title: Record<string, string>;
  description: Record<string, string> | null;
  /** Made by the user, not built in. */
  own: boolean;
  /** Resource types that it suits, website for website.wordpress too; any if empty. */
  types: string[];
  strategy: string | null;
  /** Options of its strategy. */
  options: Record<string, unknown>;
  collection: string | null;
  schedule: ScheduleSection | null;
  /** What else of the project file it fills in. */
  sections: string[];
}

export interface Templates {
  /** Those without errors, by name. */
  templates: Template[];
}

export interface Timeline {
  /** The oldest first, without damaged ones. */
  captures: TimelineCapture[];
  damaged: number;
}

export interface TimelineCapture {
  /** What the project had at that time. */
  counts: StateCounts;
  /** What this capture found. */
  changes: DiffCounts;
  capture_id: string;
  started_at: string | null;
  /** It says what it checked. What is gone can be known only from such a capture. */
  checked: boolean;
  kinds: Record<string, TimelineNumbers>;
}

export interface TimelineNumbers {
  /** What the project had at that time. */
  counts: StateCounts;
  /** What this capture found. */
  changes: DiffCounts;
}

export interface UnfinishedCapture {
  capture_id: string | null;
  strategy: string | null;
  started_at: string | null;
}

export interface Upload {
  upload_id: string;
  name: string;
  bytes: number;
  /** What it is for, by its name: a list of links, a web archive or a package of Maruvan. None: Maruvan does not take it. */
  kind: "links" | "archive" | "package" | null;
  /** waiting: for its content. ready: to be imported. used: imported, or a list that gave its links. */
  state: "waiting" | "receiving" | "ready" | "failed" | "used";
  error: Failure | null;
  /** Those of a list, each of them once. */
  links: string[] | null;
}

export interface UploadFile {
  name: string;
  bytes: number;
}

export interface Uploads {
  files: Upload[];
  /** Bytes that the disk needs for a moment to import all of them: for the copies and for what is made from them. */
  needed: number;
  /** Bytes that are free above the reserve. */
  free: number;
  fits: boolean;
}

export interface UploadsRequest {
  /** At most 500. */
  files: UploadFile[];
}

export interface Usage {
  storage: string;
  counted_at: string;
  bytes: number;
  files: number;
  /** Bytes that were saved because captures share files. */
  shared: number;
  /** Files and folders that could not be looked at. */
  unread: number;
  disk: UsageDisk;
  parts: UsagePart[];
  /** Of the part captures. */
  kinds: UsageKind[];
  /** The largest first. */
  collections: UsageCollection[];
  /** The largest first. */
  projects: UsageProject[];
}

export interface UsageCollection {
  name: string;
  bytes: number;
  files: number;
}

export interface UsageDisk {
  free: number;
  total: number;
  /** Captures pause when less than this is free (FR-JOB-09). */
  reserve: number;
}

export interface UsageKind {
  /** What the files of projects are. web: recorded pages and answers of servers; data: entities, lists, manifests and logs. */
  kind: "web" | "video" | "audio" | "image" | "document" | "archive" | "data" | "other";
  bytes: number;
  files: number;
}

export interface UsagePart {
  /** derived: the search index and other data that Maruvan can make again. */
  part: "captures" | "trash" | "derived" | "catalog" | "other";
  bytes: number;
  files: number;
}

export interface UsageProject {
  project_id: string | null;
  /** The catalog has the project, so it has a page. */
  listed: boolean;
  collection: string;
  name: string;
  title: string;
  bytes: number;
  files: number;
  /** Bytes of interrupted captures, a part of bytes. */
  unfinished: number;
}

export interface UsageRequest {
  /** Count also when nothing seems to have changed since. */
  again?: boolean;
}

export interface VideoChapter {
  start: number;
  title: string | null;
}

export interface VideoChoice {
  id: string;
  name: string;
  /** How many lists it is in. */
  depth: number;
  videos: number;
}

export interface VideoCue {
  start: number;
  end: number;
  text: string;
}

export interface VideoDetail {
  id: string;
  title: string | null;
  /** The title with the words that were found. */
  title_runs: FeedRun[];
  /** The video in all captures. */
  objects: ObjectName[];
  url: string | null;
  created_at: string | null;
  author: string | null;
  listed_in: VideoTitle | null;
  /** Seconds. */
  duration: number | null;
  views: number | null;
  /** In the capture. */
  comments: number;
  /** The part that a search found. */
  summary: FeedRun[];
  /** Of the cover, on an origin of its own. */
  picture: string | null;
  /** Whether the capture has the video itself. */
  state: "saved" | "missing" | "away";
  nodes: FileNode[];
  /** Only the beginning of the description is here. */
  cut: boolean;
  /** The capture that has the text, when it is not here. */
  away: string | null;
  likes: number | null;
  /** How many its site said there are. */
  listed_comments: number | null;
  chapters: VideoChapter[];
  tags: string[];
  categories: string[];
  facts: Record<string, string>;
  files: VideoFile[];
  /** In the list that the filter leaves. */
  place: number | null;
  previous: VideoTitle | null;
  next: VideoTitle | null;
  /** What else the capture knows of it. */
  entity: Record<string, unknown>;
}

export interface VideoEntry {
  id: string;
  title: string | null;
  /** The title with the words that were found. */
  title_runs: FeedRun[];
  /** The video in all captures. */
  objects: ObjectName[];
  url: string | null;
  created_at: string | null;
  author: string | null;
  listed_in: VideoTitle | null;
  /** Seconds. */
  duration: number | null;
  views: number | null;
  /** In the capture. */
  comments: number;
  /** The part that a search found. */
  summary: FeedRun[];
  /** Of the cover, on an origin of its own. */
  picture: string | null;
  /** Whether the capture has the video itself. */
  state: "saved" | "missing" | "away";
}

export interface VideoFile {
  id: string;
  /** subtitles: somebody wrote them; captions: a machine made them. */
  role: "video" | "subtitles" | "captions" | "thumbnail" | "other";
  name: string;
  lang: string | null;
  size: number | null;
  mime: string | null;
  state: "saved" | "missing" | "away";
  /** The capture that has the file, when it is not here. */
  away: string | null;
  /** The player that takes it, if its format is one that browsers know. */
  plays: "video" | "audio" | null;
  /** Subtitles that can be read as text. */
  words: boolean;
  program: boolean;
  width: number | null;
  height: number | null;
  url: string | null;
}

export interface VideoList {
  total: number;
  offset: number;
  videos: VideoEntry[];
}

export interface VideoLists {
  total: number;
  lists: VideoChoice[];
  chosen: VideoChoice | null;
}

export interface VideoPlace {
  kind: "video" | "list";
  item: string;
  /** The place of a comment among those of the video. */
  comment: number | null;
}

export interface VideoSource {
  id: string;
  kind: "channel" | "playlist";
  title: string | null;
  objects: ObjectName[];
  url: string | null;
  author: string | null;
  nodes: FileNode[];
  /** The capture that has the text, when it is not here. */
  away: string | null;
  followers: number | null;
  views: number | null;
  /** How many videos the source had in it. */
  listed: number | null;
  /** How many of them the capture has. */
  videos: number;
}

export interface VideoSubtitles {
  cues: VideoCue[];
  /** There is more in the file. */
  cut: boolean;
}

export interface VideoTitle {
  id: string;
  title: string | null;
}

export interface VideosAbout {
  videos: number;
  lists: number;
  comments: number;
  first_day: string | null;
  last_day: string | null;
  captured_at: string | null;
  /** The video, when there is no other. */
  only: string | null;
  sorts: ("newest" | "oldest" | "listed" | "views")[];
  /** The usual one of the list. */
  sort: "newest" | "oldest" | "listed" | "views";
  /** The list that was asked for, or the one that has everything in it. */
  source: VideoSource | null;
}

export interface View {
  capture_id: string;
  /** The path of the page for an iframe or a new tab. None for a feed, for files, for posts and for videos, which the interface shows itself. */
  url: string | null;
  mode: "feed" | "files" | "posts" | "videos" | "replay" | "static";
  /** The entity it opened at, always one of this capture. */
  item: string | null;
  /** The capture does not have the item or the page. */
  missing: boolean;
  /** The capture is of a channel or a chat. */
  can_feed: boolean;
  /** The capture is of a folder, a storage or a file, or of a site with saved documents. */
  can_files: boolean;
  /** The capture is of a site through its CMS. */
  can_posts: boolean;
  /** The capture is of videos. */
  can_videos: boolean;
  /** The capture has a web copy. */
  can_replay: boolean;
  /** A web copy is shown as plain pages: ReplayWeb.page is not installed. */
  replay_missing: boolean;
}

export interface ViewRequest {
  /** feed: the messages of a channel; files: folders and files; posts: the posts and pages of a site from its CMS; videos: a channel, a playlist or a video; replay: the saved site; static: its content as plain pages. auto takes the first of them that suits the capture. */
  mode?: "feed" | "files" | "posts" | "videos" | "replay" | "static" | "auto";
  language?: "en" | "ru" | "hy" | "fr" | "de" | null;
  /** An entity to open the capture at, such as a found page. One of another capture of the project stands for the same object in this one. */
  item?: string | null;
  /** An address to open the saved site at, when there is no item. */
  page?: string | null;
}

export interface DetectionResult {
  input: string;
  normalized_url: string;
  final_url?: string | null;
  detected_at: string;
  /** Overall reachability of the input (FR-DET-08). */
  availability?: "available" | "redirected" | "not_found" | "gone" | "blocked" | "unreachable" | "tls_error";
  /** Why the server certificate failed the check, in the words of OpenSSL, such as 'certificate has expired' (FR-DET-08). */
  tls_problem?: string;
  /** Present when the site dropped the connection before it answered (a reset, or its end inside the TLS handshake), also when it was asked again; availability is then 'unreachable'. Often temporary: detect the link again. It says nothing about the certificate (FR-DET-08). */
  connection_lost?: true;
  /** Present when the certificate failed the check and detection went on without it, as asked (--no-tls-verify); a project drafted from this result sets network.tls_verify: false (FR-NET-03). */
  tls_verify?: false;
  /** Present when detection went through a proxy given to it (--proxy, or network.proxy of the project); the URL is not shown, as it may hold a password (FR-DET-17). */
  proxy?: "configured";
  /** Language of the pros, cons and warnings of the strategies: ru, en, hy, fr or de, from the locale of the user. A text a plugin gives in one language only stays in it (FR-STR-15). */
  language?: string;
  candidates: Candidate[];
}

export interface Candidate {
  candidate_id: string;
  resource_type: string;
  scope: string;
  canonical_url: string;
  platform?: string | null;
  title?: string | null;
  confidence: number;
  evidence?: string[];
  access?: Record<string, unknown>;
  estimate?: Record<string, number | null>;
  attributes?: Record<string, unknown>;
  strategies: Assessment[];
}

export interface Assessment {
  strategy_id: string;
  recommended: boolean;
  /** The strategies of a candidate are ordered by it, the best first; the first one is recommended (FR-STR-04). */
  score?: number;
  /** The criteria the score comes from, each from 0 (worst) to 1 (best) (FR-STR-04). Absent when the strategy gives only a score. */
  rating?: { completeness: number; speed: number; access: number; reliability: number };
  applicable?: boolean;
  pros?: string[];
  cons?: string[];
  warnings?: string[];
  /** What detection can tell without more requests (FR-STR-16); an unknown number is left out. The dry run of a project counts more exactly. */
  estimate?: Record<string, unknown>;
  requires?: string[];
}

export const OPERATIONS = {
  session: ["POST", "/session"],
  status: ["GET", "/status"],
  set_preferences: ["POST", "/preferences"],
  detect: ["POST", "/detect"],
  get_detection: ["GET", "/detect/{detection_id}"],
  cancel_detection: ["DELETE", "/detect/{detection_id}"],
  detect_batch: ["POST", "/batches"],
  get_batch: ["GET", "/batches/{batch_id}"],
  cancel_batch: ["DELETE", "/batches/{batch_id}"],
  detect_again: ["POST", "/batches/{batch_id}/again"],
  announce_files: ["POST", "/uploads"],
  receive_file: ["PUT", "/uploads/{upload_id}"],
  remove_file: ["DELETE", "/uploads/{upload_id}"],
  import_files: ["POST", "/imports"],
  get_import: ["GET", "/imports/{import_id}"],
  cancel_import: ["DELETE", "/imports/{import_id}"],
  strategies: ["GET", "/strategies"],
  templates: ["GET", "/templates"],
  collections: ["GET", "/collections"],
  usage: ["GET", "/storage/usage"],
  count_usage: ["POST", "/storage/usage"],
  search: ["GET", "/search"],
  projects: ["GET", "/projects"],
  create_project: ["POST", "/projects"],
  project: ["GET", "/projects/{project_id}"],
  change_project: ["PATCH", "/projects/{project_id}"],
  run_project: ["POST", "/projects/{project_id}/run"],
  marks: ["POST", "/projects/{project_id}/marks"],
  history: ["GET", "/projects/{project_id}/history"],
  timeline: ["GET", "/projects/{project_id}/timeline"],
  project_text: ["GET", "/projects/{project_id}/yaml"],
  replace_project: ["PUT", "/projects/{project_id}/yaml"],
  notify_rules: ["GET", "/projects/{project_id}/notify"],
  set_notify_rules: ["PUT", "/projects/{project_id}/notify"],
  remove_notify_rules: ["DELETE", "/projects/{project_id}/notify"],
  keep: ["GET", "/projects/{project_id}/keep"],
  set_keep: ["PUT", "/projects/{project_id}/keep"],
  remove_keep: ["DELETE", "/projects/{project_id}/keep"],
  capture: ["GET", "/captures/{capture_id}"],
  view: ["POST", "/captures/{capture_id}/view"],
  state: ["GET", "/captures/{capture_id}/state"],
  diff: ["GET", "/captures/{capture_id}/diff/{other_id}"],
  diff_text: ["GET", "/captures/{capture_id}/diff/{other_id}/text"],
  feed: ["GET", "/captures/{capture_id}/feed"],
  feed_items: ["GET", "/captures/{capture_id}/feed/items"],
  feed_place: ["GET", "/captures/{capture_id}/feed/place"],
  feed_days: ["GET", "/captures/{capture_id}/feed/days"],
  feed_media: ["GET", "/captures/{capture_id}/feed/media"],
  files: ["GET", "/captures/{capture_id}/files"],
  file_list: ["GET", "/captures/{capture_id}/files/list"],
  file_folders: ["GET", "/captures/{capture_id}/files/folders"],
  file_item: ["GET", "/captures/{capture_id}/files/item"],
  file_content: ["GET", "/captures/{capture_id}/files/content"],
  package: ["GET", "/captures/{capture_id}/package"],
  package_list: ["GET", "/captures/{capture_id}/package/list"],
  package_folders: ["GET", "/captures/{capture_id}/package/folders"],
  package_item: ["GET", "/captures/{capture_id}/package/item"],
  package_content: ["GET", "/captures/{capture_id}/package/content"],
  package_log: ["GET", "/captures/{capture_id}/package/log"],
  record_list: ["GET", "/captures/{capture_id}/package/records"],
  record: ["GET", "/captures/{capture_id}/package/record"],
  record_content: ["GET", "/captures/{capture_id}/package/record/content"],
  posts: ["GET", "/captures/{capture_id}/posts"],
  post_list: ["GET", "/captures/{capture_id}/posts/list"],
  post_terms: ["GET", "/captures/{capture_id}/posts/terms"],
  post_place: ["GET", "/captures/{capture_id}/posts/place"],
  post_item: ["GET", "/captures/{capture_id}/posts/item"],
  post_comments: ["GET", "/captures/{capture_id}/posts/comments"],
  videos: ["GET", "/captures/{capture_id}/videos"],
  video_lists: ["GET", "/captures/{capture_id}/videos/lists"],
  video_list: ["GET", "/captures/{capture_id}/videos/list"],
  video_place: ["GET", "/captures/{capture_id}/videos/place"],
  video_item: ["GET", "/captures/{capture_id}/videos/item"],
  video_subtitles: ["GET", "/captures/{capture_id}/videos/subtitles"],
  video_comments: ["GET", "/captures/{capture_id}/videos/comments"],
  jobs: ["GET", "/jobs"],
  job: ["GET", "/jobs/{job_id}"],
  pause_job: ["POST", "/jobs/{job_id}/pause"],
  resume_job: ["POST", "/jobs/{job_id}/resume"],
  cancel_job: ["POST", "/jobs/{job_id}/cancel"],
  notifications: ["GET", "/notifications"],
  read_notifications: ["POST", "/notifications/read"],
  schedules: ["GET", "/schedules"],
  schedule: ["GET", "/schedules/{project_id}"],
  set_schedule: ["PUT", "/schedules/{project_id}"],
  remove_schedule: ["DELETE", "/schedules/{project_id}"],
  pause_schedule: ["POST", "/schedules/{project_id}/pause"],
  resume_schedule: ["POST", "/schedules/{project_id}/resume"],
} as const;

export interface Operations {
  /** Give the token for the code in the address the browser was opened with. A code works once and for a short time. */
  session: { path: undefined; query: undefined; body: SessionRequest; answer: Session; };
  /** The state of the server and of the storage. */
  status: { path: undefined; query: undefined; body: undefined; answer: Status; };
  /** Keep the language and the theme of the interface (FR-UI-06, FR-UI-07). They are in the settings file: the address of the interface, and with it what a browser stores for it, is another one in every run. */
  set_preferences: { path: undefined; query: undefined; body: PreferencesRequest; answer: Preferences; };
  /** Start to recognize a link. The event ``detect.finished`` tells when it is done. */
  detect: { path: undefined; query: undefined; body: DetectRequest; answer: Detection; };
  /** A detection: its state and, when it is done, what can be saved and how. */
  get_detection: { path: { detection_id: string }; query: { language?: "en" | "ru" | "hy" | "fr" | "de" | null }; body: undefined; answer: Detection; };
  /** Stop a detection (FR-UI-02). */
  cancel_detection: { path: { detection_id: string }; query: undefined; body: undefined; answer: Detection; };
  /** Start to recognize a list of links (FR-UI-01). The event ``detect.batch`` tells when more of them are done, and when all are. */
  detect_batch: { path: undefined; query: undefined; body: BatchRequest; answer: Batch; };
  /** A list of links: what each is, how the policies would save it, and the project that was made from it or that has the same address. */
  get_batch: { path: { batch_id: string }; query: { language?: "en" | "ru" | "hy" | "fr" | "de" | null }; body: undefined; answer: Batch; };
  /** Stop to recognize a list of links. Those that are done stay. */
  cancel_batch: { path: { batch_id: string }; query: undefined; body: undefined; answer: Batch; };
  /** Recognize some links of a list once more. */
  detect_again: { path: { batch_id: string }; query: undefined; body: AgainRequest; answer: Batch; };
  /** Name files before they are sent (FR-UI-14): what each of them is for, and whether the disk has room for all. */
  announce_files: { path: undefined; query: undefined; body: UploadsRequest; answer: Uploads; };
  /** Send the content of a file. A list of links gives its links and is not kept. */
  receive_file: { path: { upload_id: string }; query: undefined; body: Blob; answer: Upload; };
  /** Forget a file that was not imported. */
  remove_file: { path: { upload_id: string }; query: undefined; body: undefined; answer: Upload; };
  /** Import files that were sent: web archives as new projects, and packages of Maruvan into theirs. The event ``import.updated`` tells how it goes. */
  import_files: { path: undefined; query: undefined; body: ImportRequest; answer: Import; };
  /** An import: what became of each file. */
  get_import: { path: { import_id: string }; query: undefined; body: undefined; answer: Import; };
  /** Stop an import. What is imported already stays. */
  cancel_import: { path: { import_id: string }; query: undefined; body: undefined; answer: Import; };
  /** The installed strategies with the JSON Schemas of their options. */
  strategies: { path: undefined; query: undefined; body: undefined; answer: Strategies; };
  /** The templates for a new project (FR-PRJ-11). One with an error is left out: `maruvan templates list` says what is wrong with it. */
  templates: { path: undefined; query: undefined; body: undefined; answer: Templates; };
  /** Collections that have projects. */
  collections: { path: undefined; query: undefined; body: undefined; answer: Collections; };
  /** What the storage takes on the disk, as it was counted last (FR-STO-10). */
  usage: { path: undefined; query: undefined; body: undefined; answer: StorageUsage; };
  /** Count what the storage takes on the disk, unless the last count still holds. The event ``usage.updated`` tells how far it is and when it is ready. */
  count_usage: { path: undefined; query: undefined; body: UsageRequest; answer: StorageUsage; };
  /** Search in all captures of the storage (FR-SRCH-02). The first page has the facets. */
  search: { path: undefined; query: { q?: string; collection?: string | null; project?: string | null; kind?: string | null; platform?: string | null; type?: string | null; author?: string | null; since?: string | null; until?: string | null; sort?: "relevance" | "newest" | "oldest"; limit?: number; cursor?: string | null }; body: undefined; answer: SearchPage; };
  /** Projects, the last captured first. */
  projects: { path: undefined; query: { q?: string | null; collection?: string | null; limit?: number; cursor?: string | null }; body: undefined; answer: Projects; };
  /** Make a project from a detection and save it. The project file is the one that ``maruvan project new`` would write. */
  create_project: { path: undefined; query: undefined; body: ProjectRequest; answer: ProjectCreated; };
  /** A project with its captures, the newest first. */
  project: { path: { project_id: string }; query: undefined; body: undefined; answer: ProjectDetail; };
  /** Change some fields in the file of the project, which keeps its comments and the order of its keys (FR-PRJ-03). */
  change_project: { path: { project_id: string }; query: undefined; body: ProjectChange; answer: ProjectText; };
  /** Queue a new capture of a project. */
  run_project: { path: { project_id: string }; query: undefined; body: RunRequest; answer: Started; };
  /** What the captures of a project say of these objects (FR-VIEW-24): changed, gone or missing, and since when. */
  marks: { path: { project_id: string }; query: undefined; body: MarksRequest; answer: Marks; };
  /** When an object of a project came, changed and went, and its versions (FR-VER-06). */
  history: { path: { project_id: string }; query: { kind?: string; native_id?: string }; body: undefined; answer: ObjectHistory; };
  /** How many objects a project had at each of its captures, and how many changed (FR-DIFF-04). */
  timeline: { path: { project_id: string }; query: undefined; body: undefined; answer: Timeline; };
  /** The file of a project, with what is wrong in it. */
  project_text: { path: { project_id: string }; query: undefined; body: undefined; answer: ProjectText; };
  /** Write another file of the project. One with an error is not written, and neither is one of another project: the id, the name and the collection stay. */
  replace_project: { path: { project_id: string }; query: undefined; body: ProjectTextRequest; answer: ProjectText; };
  /** What a project tells. */
  notify_rules: { path: { project_id: string }; query: undefined; body: undefined; answer: NotifyRules; };
  /** Write the rules into the project (FR-PRJ-03). */
  set_notify_rules: { path: { project_id: string }; query: undefined; body: NotifyRulesRequest; answer: NotifyRules; };
  /** The project tells of everything when it has a schedule, else of nothing. */
  remove_notify_rules: { path: { project_id: string }; query: undefined; body: undefined; answer: NotifyRules; };
  /** Which captures of a project stay, and why. */
  keep: { path: { project_id: string }; query: undefined; body: undefined; answer: Keep; };
  /** Write the rules into the project (FR-PRJ-03). Nothing goes before the next capture. */
  set_keep: { path: { project_id: string }; query: undefined; body: KeepRequest; answer: Keep; };
  /** All captures of the project stay. */
  remove_keep: { path: { project_id: string }; query: undefined; body: undefined; answer: Keep; };
  /** Where a capture came from, how complete it is and how to check and cite it. */
  capture: { path: { capture_id: string }; query: undefined; body: undefined; answer: CaptureDetail; };
  /** Open a capture (FR-VIEW-01, FR-VIEW-06): the address of its page, for an iframe or a tab, or the word that the interface shows it itself, as a feed, files, posts or videos. With ``item`` it opens at an entity, in a viewer that shows it (FR-SRCH-05). When somebody goes to another capture, what was open there opens here too (FR-VIEW-13). */
  view: { path: { capture_id: string }; query: undefined; body: ViewRequest; answer: View; };
  /** What a project had at the time of a capture, and what it did not have any more (FR-VER-06). */
  state: { path: { capture_id: string }; query: { state?: "there" | "missing" | "gone" | null; kind?: string | null; limit?: number; cursor?: string | null }; body: undefined; answer: CaptureState; };
  /** What is new, changed, gone, back or missing between two captures of a project (FR-DIFF-01…03), in any order: the one that was made first is ``earlier``. Of pages that a browser recorded, both screenshots (FR-DIFF-05). */
  diff: { path: { capture_id: string; other_id: string }; query: { change?: "new" | "changed" | "gone" | "returned" | "missing" | null; kind?: string | null; limit?: number; cursor?: string | null }; body: undefined; answer: CaptureDiff; };
  /** All places where the text of one object differs between two captures. */
  diff_text: { path: { capture_id: string; other_id: string }; query: { kind?: string; native_id?: string }; body: undefined; answer: DiffText; };
  /** The channel of a capture (FR-VIEW-20) and what its feed can be filtered by. */
  feed: { path: { capture_id: string }; query: undefined; body: undefined; answer: FeedAbout; };
  /** Messages of a channel from any place on (FR-VIEW-21), or comments to one. */
  feed_items: { path: { capture_id: string }; query: { q?: string | null; kind?: "photo" | "video" | "audio" | "document" | "sticker" | "link" | "poll" | null; since?: string | null; until?: string | null; thread?: string; offset?: number; limit?: number; newest?: boolean }; body: undefined; answer: FeedPage; };
  /** The place of a message, or of the first one of a day. */
  feed_place: { path: { capture_id: string }; query: { q?: string | null; kind?: "photo" | "video" | "audio" | "document" | "sticker" | "link" | "poll" | null; since?: string | null; until?: string | null; thread?: string; item?: string | null; day?: string | null; newest?: boolean }; body: undefined; answer: FeedPlace; };
  /** The days with messages and how many each has. */
  feed_days: { path: { capture_id: string }; query: { q?: string | null; kind?: "photo" | "video" | "audio" | "document" | "sticker" | "link" | "poll" | null; since?: string | null; until?: string | null; thread?: string }; body: undefined; answer: FeedDays; };
  /** Saved media of a channel, the newest first (FR-VIEW-26). */
  feed_media: { path: { capture_id: string }; query: { kind?: "photo" | "video" | "audio" | "document" | "sticker" | "other"; offset?: number; limit?: number }; body: undefined; answer: FeedGallery; };
  /** How much a capture of a folder, a storage or a file has. */
  files: { path: { capture_id: string }; query: undefined; body: undefined; answer: FilesAbout; };
  /** A part of a folder, or of what a search by name finds (FR-VIEW-30). */
  file_list: { path: { capture_id: string }; query: { sort?: "name" | "size" | "date" | "type"; reverse?: boolean; folder?: string; q?: string | null; type?: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other" | null; offset?: number; limit?: number }; body: undefined; answer: FileList; };
  /** The folders inside one, for the tree (FR-VIEW-30). */
  file_folders: { path: { capture_id: string }; query: { parent?: string }; body: undefined; answer: FileFolders; };
  /** Everything that is known of a file or a folder (FR-VIEW-32). */
  file_item: { path: { capture_id: string }; query: { sort?: "name" | "size" | "date" | "type"; reverse?: boolean; item?: string; type?: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other" | null }; body: undefined; answer: FileDetail; };
  /** The beginning of a text, a Markdown document or a table (FR-VIEW-31). */
  file_content: { path: { capture_id: string }; query: { item?: string }; body: undefined; answer: FileContent; };
  /** The files of a package (FR-VIEW-60): how many there are, and those to begin with. */
  package: { path: { capture_id: string }; query: undefined; body: undefined; answer: PackageAbout; };
  /** A part of a folder of the package at any place, or the files whose name has the words. */
  package_list: { path: { capture_id: string }; query: { sort?: "name" | "size" | "date" | "type"; reverse?: boolean; folder?: string; q?: string | null; type?: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other" | null; offset?: number; limit?: number }; body: undefined; answer: FileList; };
  /** The folders of the package inside one, for the tree. */
  package_folders: { path: { capture_id: string }; query: { parent?: string }; body: undefined; answer: FileFolders; };
  /** A file of the package: its purpose, its checksum in the manifest, and whether the file still has it. */
  package_item: { path: { capture_id: string }; query: { sort?: "name" | "size" | "date" | "type"; reverse?: boolean; item?: string; type?: "folder" | "image" | "video" | "audio" | "pdf" | "document" | "table" | "slides" | "text" | "archive" | "program" | "other" | null }; body: undefined; answer: FileDetail; };
  /** The beginning of a text of the package, also of a compressed one, as data. */
  package_content: { path: { capture_id: string }; query: { item?: string }; body: undefined; answer: FileContent; };
  /** The events of the job log from any place on. */
  package_log: { path: { capture_id: string }; query: { part?: "all" | "messages" | "problems"; offset?: number; limit?: number }; body: undefined; answer: PackageLog; };
  /** The records of a WARC file from any place on (FR-VIEW-61). */
  record_list: { path: { capture_id: string }; query: { file?: string; q?: string | null; type?: string | null; offset?: number; limit?: number }; body: undefined; answer: RecordList; };
  /** A record of a WARC file: its headers, those of HTTP, and what goes with it. */
  record: { path: { capture_id: string }; query: { file?: string; q?: string | null; type?: string | null; record?: string }; body: undefined; answer: RecordDetail; };
  /** The beginning of the content of a record, as data. */
  record_content: { path: { capture_id: string }; query: { file?: string; record?: string }; body: undefined; answer: FileContent; };
  /** How much a capture of a site through its CMS has, and what its posts can be filtered by. Its media are files: /captures/{capture_id}/files. */
  posts: { path: { capture_id: string }; query: undefined; body: undefined; answer: PostsAbout; };
  /** Posts from any place on, or the pages of the site in their order (FR-VIEW-40). */
  post_list: { path: { capture_id: string }; query: { q?: string | null; category?: string | null; tag?: string | null; author?: string | null; since?: string | null; until?: string | null; oldest?: boolean; kind?: "post" | "page"; offset?: number; limit?: number }; body: undefined; answer: PostList; };
  /** The categories, the tags or the authors that posts can be filtered by. */
  post_terms: { path: { capture_id: string }; query: { kind?: "category" | "tag" | "author"; q?: string | null; chosen?: string | null; limit?: number }; body: undefined; answer: PostTerms; };
  /** What shows a post, a comment or a medium. */
  post_place: { path: { capture_id: string }; query: { item?: string }; body: undefined; answer: PostPlace; };
  /** A post or a page with its text (FR-VIEW-41). */
  post_item: { path: { capture_id: string }; query: { q?: string | null; category?: string | null; tag?: string | null; author?: string | null; since?: string | null; until?: string | null; oldest?: boolean; item?: string }; body: undefined; answer: PostDetail; };
  /** The comments of a post, each after the one that it answers. */
  post_comments: { path: { capture_id: string }; query: { item?: string; offset?: number; limit?: number }; body: undefined; answer: Comments; };
  /** How many videos a capture has, and the channel or the playlist that they are in (FR-VIEW-50). */
  videos: { path: { capture_id: string }; query: { list?: string | null }; body: undefined; answer: VideosAbout; };
  /** The channels and the playlists that videos can be filtered by. */
  video_lists: { path: { capture_id: string }; query: { q?: string | null; chosen?: string | null; limit?: number }; body: undefined; answer: VideoLists; };
  /** Videos from any place on. */
  video_list: { path: { capture_id: string }; query: { q?: string | null; list?: string | null; since?: string | null; until?: string | null; sort?: "newest" | "oldest" | "listed" | "views" | null; offset?: number; limit?: number }; body: undefined; answer: VideoList; };
  /** What shows a video, a comment, a file or a list. */
  video_place: { path: { capture_id: string }; query: { item?: string }; body: undefined; answer: VideoPlace; };
  /** A video with its description, its chapters and its files. */
  video_item: { path: { capture_id: string }; query: { q?: string | null; list?: string | null; since?: string | null; until?: string | null; sort?: "newest" | "oldest" | "listed" | "views" | null; item?: string }; body: undefined; answer: VideoDetail; };
  /** What is said in a video and when, from one of its files with subtitles. */
  video_subtitles: { path: { capture_id: string }; query: { item?: string }; body: undefined; answer: VideoSubtitles; };
  /** The comments of a video, each after the one that it answers. */
  video_comments: { path: { capture_id: string }; query: { item?: string; offset?: number; limit?: number }; body: undefined; answer: Comments; };
  /** Jobs, the newest first. */
  jobs: { path: undefined; query: { group?: "all" | "open" | "attention" | "finished"; limit?: number; cursor?: string | null }; body: undefined; answer: Jobs; };
  /** A job and its journal. */
  job: { path: { job_id: string }; query: { after?: number | null; limit?: number; saved?: boolean }; body: undefined; answer: JobDetail; };
  /** Stop a job and keep what was saved, to go on later (FR-JOB-14). */
  pause_job: { path: { job_id: string }; query: undefined; body: undefined; answer: Started; };
  /** Queue a paused job again, or one that stopped at a limit: with ``limit``, the new value is written into the project first (FR-JOB-16). */
  resume_job: { path: { job_id: string }; query: undefined; body: ResumeRequest; answer: Started; };
  /** Stop a job for good. With ``discard`` its unfinished capture goes to the trash: the run of a running job moves it, and here it is done for a job that nobody runs. */
  cancel_job: { path: { job_id: string }; query: undefined; body: CancelRequest; answer: Started; };
  /** What happened while nobody looked (FR-SCH-04). */
  notifications: { path: undefined; query: { unread?: boolean; every?: boolean; project_id?: string | null; limit?: number; cursor?: string | null }; body: undefined; answer: Notifications; };
  /** Mark notifications as read; the answer has no list, only how many are not read. */
  read_notifications: { path: undefined; query: undefined; body: ReadRequest; answer: Notifications; };
  /** The projects that run by themselves (FR-SCH-01). */
  schedules: { path: undefined; query: undefined; body: undefined; answer: Schedules; };
  /** When a project runs by itself, if it does. */
  schedule: { path: { project_id: string }; query: undefined; body: undefined; answer: Schedule; };
  /** Write the schedule into the project (FR-PRJ-03); a paused one goes on. */
  set_schedule: { path: { project_id: string }; query: undefined; body: ScheduleRequest; answer: Schedule; };
  /** The project runs only on request from now on. */
  remove_schedule: { path: { project_id: string }; query: undefined; body: undefined; answer: Schedule; };
  /** Stop the schedule for a time; a run in the queue stays there. */
  pause_schedule: { path: { project_id: string }; query: undefined; body: undefined; answer: Schedule; };
  /** Let a paused schedule go on, an interval after the last capture. */
  resume_schedule: { path: { project_id: string }; query: undefined; body: undefined; answer: Schedule; };
}
