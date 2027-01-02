import { useQuery } from "@tanstack/react-query";
import { memo, type ReactNode, type RefObject, useEffect, useMemo, useRef, useState } from "react";
import { call } from "../api/client.ts";
import type { VideoChapter, VideoCue, VideoDetail, VideoFile } from "../api/schema.ts";
import { asWords, begunAt, inOrder, spokenAt } from "../cues.ts";
import { formatLength } from "../format.ts";
import { useText } from "../i18n.ts";
import { Loading, Problem } from "./basic.tsx";
import { Field } from "./filter.tsx";

/** Goes to a second of the video; nothing when there is no player for it. */
type Seek = ((seconds: number) => void) | null;

/** What a file with subtitles is called: its language, and who made it. */
export function useWordsName(): (file: VideoFile) => string {
  const { t, languageName } = useText();
  return ({ lang, role }) => {
    const name = lang ? languageName(lang) : t("videos.language_unknown");
    return role === "captions" ? t("videos.automatic", { name }) : name;
  };
}

/** A video with its chapters and its subtitles (FR-VIEW-50). Both lead to their place in it. */
export function Player({ capture, video }: { capture: string; video: VideoDetail }) {
  const { t } = useText();
  const film = video.files.find((one) => one.plays !== null && one.url !== null);
  const media = useRef<HTMLMediaElement>(null);
  const [broken, setBroken] = useState(false);
  const [time, setTime] = useState(0);
  const playing = film !== undefined && !broken;
  const seek: Seek = playing
    ? (seconds) => {
        if (!media.current) return;
        media.current.currentTime = seconds;
        media.current.play().catch(() => {}); // it stays there, and the user starts it
      }
    : null;
  const shared = {
    src: film?.url ?? "",
    controls: true,
    preload: "metadata",
    "aria-label": video.title ?? t("posts.untitled"),
    onTimeUpdate: () => setTime(media.current?.currentTime ?? 0),
    onError: () => setBroken(true),
  } as const;
  return (
    <div className="player">
      {film?.plays === "video" && !broken && (
        <video
          ref={media as RefObject<HTMLVideoElement>}
          poster={video.picture ?? undefined}
          style={film.width && film.height ? { aspectRatio: film.width / film.height } : undefined}
          {...shared}
        />
      )}
      {film?.plays === "audio" && !broken && (
        <audio ref={media as RefObject<HTMLAudioElement>} {...shared} />
      )}
      {!playing && <NoPlayer video={video} />}
      <Chapters chapters={video.chapters} time={playing ? time : -1} seek={seek} />
      <Subtitles capture={capture} video={video} media={media} time={time} seek={seek} />
    </div>
  );
}

/** Why there is nothing to play. */
function NoPlayer({ video }: { video: VideoDetail }) {
  const { t } = useText();
  const file = video.files.find((one) => one.role === "video");
  return (
    <>
      {video.picture && <img src={video.picture} alt={t("videos.cover")} />}
      <p className="note">
        {file?.away
          ? t("files.away_text", { capture: file.away })
          : file?.url
            ? t("videos.not_played")
            : t("videos.no_file")}{" "}
        {file?.url && (
          <a href={`${file.url}?download`} download>
            {t("files.download")}
          </a>
        )}
      </p>
    </>
  );
}

/** A moment of the video: a button, or only the words when there is no player. */
function Moment({ start, seek, children }: { start: number; seek: Seek; children: ReactNode }) {
  const time = <span className="time">{formatLength(Math.floor(start))}</span>;
  if (!seek) {
    return (
      <div>
        {time} <span>{children}</span>
      </div>
    );
  }
  return (
    <button type="button" onClick={() => seek(start)}>
      {time} <span>{children}</span>
    </button>
  );
}

function Chapters({
  chapters,
  time,
  seek,
}: {
  chapters: VideoChapter[];
  time: number;
  seek: Seek;
}) {
  const { t, number } = useText();
  const ordered = useMemo(() => inOrder(chapters), [chapters]);
  if (ordered.length === 0) return null;
  const now = begunAt(ordered, time);
  return (
    <section>
      <h3>{t("videos.chapters")}</h3>
      <ol className="moments">
        {ordered.map((one, index) => (
          <li key={`${one.start} ${one.title}`} aria-current={index === now ? "true" : undefined}>
            <Moment start={one.start} seek={seek}>
              {one.title ?? t("videos.chapter", { number: number(index + 1) })}
            </Moment>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** The subtitles over the picture, and all of their words below it. */
function Subtitles({
  capture,
  video,
  media,
  time,
  seek,
}: {
  capture: string;
  video: VideoDetail;
  media: RefObject<HTMLMediaElement | null>;
  time: number;
  seek: Seek;
}) {
  const { t } = useText();
  const nameOf = useWordsName();
  const files = video.files.filter((one) => one.words);
  const [chosen, setChosen] = useState("");
  const words = useQuery({
    queryKey: ["videos", capture, "subtitles", chosen],
    queryFn: () =>
      call("video_subtitles", { path: { capture_id: capture }, query: { item: chosen } }),
    enabled: chosen !== "",
  });
  const cues = chosen ? words.data?.cues : undefined;
  const track = useRef<TextTrack>(null);
  const label = t("videos.subtitles");
  useEffect(() => {
    if (!cues || !(media.current instanceof HTMLVideoElement)) return;
    // one track for all languages: a track cannot be taken away again
    track.current ??= media.current.addTextTrack("subtitles", label);
    const shown = track.current;
    shown.mode = "showing";
    const added = cues.map((cue) => new VTTCue(cue.start, cue.end, asWords(cue.text)));
    for (const cue of added) shown.addCue(cue);
    return () => {
      for (const cue of added) shown.removeCue(cue);
      shown.mode = "disabled";
    };
  }, [cues, label, media]);
  if (files.length === 0) return null;
  return (
    <section>
      <h3>{label}</h3>
      <Field label={t("videos.language")}>
        {(id) => (
          <select id={id} value={chosen} onChange={(event) => setChosen(event.target.value)}>
            <option value="">{t("videos.no_subtitles")}</option>
            {files.map((one) => (
              <option key={one.id} value={one.id}>
                {nameOf(one)}
              </option>
            ))}
          </select>
        )}
      </Field>
      {chosen && words.isPending && <Loading />}
      {words.isError && <Problem error={words.error} />}
      {cues?.length === 0 && <p>{t("videos.no_words")}</p>}
      {cues && cues.length > 0 && (
        <Transcript
          cues={cues}
          now={seek ? spokenAt(cues, time) : -1}
          lang={files.find((one) => one.id === chosen)?.lang ?? undefined}
          seek={seek}
        />
      )}
      {chosen && words.data?.cut && <p className="muted">{t("videos.words_cut")}</p>}
    </section>
  );
}

/** All that is said. It follows the video, but not while the user is in it. */
function Transcript({
  cues,
  now,
  lang,
  seek,
}: {
  cues: VideoCue[];
  now: number;
  lang: string | undefined;
  seek: Seek;
}) {
  const { t } = useText();
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const line = box.current?.querySelectorAll("li")[now];
    if (!box.current || !line) return;
    line.setAttribute("aria-current", "true");
    if (!box.current.matches(":hover, :focus-within")) {
      box.current.scrollTop = line.offsetTop - box.current.clientHeight / 2;
    }
    return () => line.removeAttribute("aria-current");
  }, [now]);
  // the newest way to seek, without making thousands of lines anew
  const way = useRef(seek);
  way.current = seek;
  const go = useMemo<Seek>(() => (seconds) => way.current?.(seconds), []);
  return (
    <section
      ref={box}
      className="transcript"
      aria-label={t("videos.transcript")}
      lang={lang}
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls needs the keyboard
      tabIndex={0}
    >
      <Lines cues={cues} seek={seek ? go : null} />
    </section>
  );
}

const Lines = memo(function Lines({ cues, seek }: { cues: VideoCue[]; seek: Seek }) {
  return (
    <ol className="moments">
      {cues.map((cue, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the words of a file do not change
        <li key={index}>
          <Moment start={cue.start} seek={seek}>
            {cue.text}
          </Moment>
        </li>
      ))}
    </ol>
  );
});
