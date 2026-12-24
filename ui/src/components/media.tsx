import { createContext, type ReactNode, useContext, useEffect, useRef, useState } from "react";
import type { FeedMedia } from "../api/schema.ts";
import { formatLength } from "../format.ts";
import { useText } from "../i18n.ts";
import { Button } from "./basic.tsx";

/** What a medium is called when it has no words of its own: "Photo", "Voice message". */
export function useMediaName(): (media: Pick<FeedMedia, "kind" | "type">) => string {
  const { named } = useText();
  return ({ kind, type }) => {
    const name = named("medium", type);
    return name === type ? named("medium", kind) : name;
  };
}

/** Opens a picture or a film in front of everything else. */
export const Enlarge = createContext<(media: FeedMedia[], index: number) => void>(() => {});

export const isSeen = (media: FeedMedia) =>
  media.url !== null && (media.kind === "photo" || media.kind === "video");

/** The media of one message (FR-VIEW-22): an album as a grid, a single picture on its own. */
export function MessageMedia({ media }: { media: FeedMedia[] }) {
  const seen = media.filter(isSeen);
  const rest = media.filter((one) => !isSeen(one));
  return (
    <>
      {seen.length > 1 && (
        <ul className="album">
          {seen.map((one, index) => (
            <li key={one.id}>
              <Picture media={one} among={seen} index={index} />
            </li>
          ))}
        </ul>
      )}
      {seen.length === 1 && seen[0]?.kind === "photo" && (
        <div className="single">
          <Picture media={seen[0]} among={seen} index={0} />
        </div>
      )}
      {seen.length === 1 && seen[0]?.kind === "video" && <Film media={seen[0]} />}
      {rest.map((one, index) => (
        <Medium key={one.id ?? `${one.type} ${one.name ?? index}`} media={one} />
      ))}
    </>
  );
}

/** A picture that opens large. A film among pictures shows its first frame. */
export function Picture({
  media,
  among,
  index,
  label,
}: {
  media: FeedMedia;
  among: FeedMedia[];
  index: number;
  label?: string;
}) {
  const { t } = useText();
  const enlarge = useContext(Enlarge);
  const name = useMediaName()(media);
  const [broken, setBroken] = useState(false);
  const text =
    label ??
    (among.length > 1 ? t("feed.part", { name, index: index + 1, total: among.length }) : name);
  if (broken) return <FileLink media={media} />;
  return (
    <button type="button" className="picture" onClick={() => enlarge(among, index)}>
      {media.kind === "video" ? (
        <>
          <video src={media.url ?? ""} preload="metadata" muted aria-hidden="true" tabIndex={-1} />
          <span className="play" aria-hidden="true" />
          <span className="unseen">{text}</span>
        </>
      ) : (
        <img
          src={media.url ?? ""}
          alt={text}
          loading="lazy"
          decoding="async"
          onError={() => setBroken(true)}
        />
      )}
    </button>
  );
}

function Film({ media }: { media: FeedMedia }) {
  const name = useMediaName()(media);
  return (
    <div className="film">
      {/* biome-ignore lint/a11y/useMediaCaption: the source gives no captions */}
      <video
        src={media.url ?? ""}
        controls
        preload="metadata"
        aria-label={name}
        loop={media.type === "animation"}
      />
      <Cut media={media} />
    </div>
  );
}

function Medium({ media }: { media: FeedMedia }) {
  const name = useMediaName()(media);
  const [broken, setBroken] = useState(false);
  if (media.url === null) return <NotSaved media={media} />;
  if (media.kind === "audio") {
    return (
      <figure className="sound">
        <figcaption>
          {name}
          {media.type === "audio" && media.name && `: ${media.name}`}
          <Length media={media} />
        </figcaption>
        {/* biome-ignore lint/a11y/useMediaCaption: the source gives no captions */}
        <audio src={media.url} controls preload="none" aria-label={name} />
        <Cut media={media} />
      </figure>
    );
  }
  if (media.kind === "sticker" && !broken) {
    if (media.mime?.startsWith("image/")) {
      return (
        <img
          className="sticker"
          src={media.url}
          alt={name}
          loading="lazy"
          onError={() => setBroken(true)}
        />
      );
    }
    if (media.mime?.startsWith("video/")) {
      return <video className="sticker" src={media.url} controls loop muted aria-label={name} />;
    }
  }
  return <FileLink media={media} />;
}

/** A file is downloaded, never opened in place (FR-VIEW-33): the server sends it so. */
export function FileLink({ media }: { media: FeedMedia }) {
  const { t, bytes } = useText();
  const name = useMediaName()(media);
  return (
    <p className="file">
      <a href={media.url ?? ""} download className="wrap">
        {media.name ?? name}
      </a>{" "}
      {media.size !== null && <span className="muted">{bytes(media.size)}</span>}
      <Cut media={media} />
      {media.program && <strong className="block">{t("feed.program")}</strong>}
    </p>
  );
}

function Length({ media }: { media: FeedMedia }) {
  if (media.duration === null) return null;
  return <span className="muted">{` ${formatLength(media.duration)}`}</span>;
}

function Cut({ media }: { media: FeedMedia }) {
  const { t } = useText();
  return media.state === "cut" ? <span className="muted"> {t("feed.cut")}</span> : null;
}

/** What the source had and the capture does not, or what has no file: a place, a contact. */
function NotSaved({ media }: { media: FeedMedia }) {
  const { t, named } = useText();
  const name = useMediaName()(media);
  const about = [media.name, media.place?.join(", ")].filter(Boolean).join(", ");
  const words = about ? `${name}: ${about}` : name;
  if (media.kind === "other" && media.type !== "unsupported")
    return <p className="file">{words}</p>;
  const state = t(media.state === "lost" ? "feed.lost" : "feed.not_saved");
  return (
    <p className="file muted">
      {`${words}. ${state}`}
      {media.reason !== null && ` (${named("skipped", media.reason)})`}
    </p>
  );
}

/** One medium in front of everything else; the arrows go to the next one (FR-VIEW-22). */
export function Lightbox({
  media,
  index,
  total,
  caption,
  onMove,
  onClose,
}: {
  /** Undefined while it is loaded. */
  media: FeedMedia | undefined;
  index: number;
  total: number;
  caption?: ReactNode;
  onMove: (index: number) => void;
  onClose: () => void;
}) {
  const { t, number } = useText();
  const box = useRef<HTMLDialogElement>(null);
  const nameOf = useMediaName();
  useEffect(() => {
    if (box.current && !box.current.open) box.current.showModal();
  }, []);
  const go = (to: number) => {
    if (to >= 0 && to < total) onMove(to);
  };
  const name = media ? nameOf(media) : t("loading");
  return (
    <dialog
      ref={box}
      className="lightbox"
      aria-label={t("feed.viewer")}
      onClose={onClose}
      onKeyDown={(event) => {
        if (event.target instanceof HTMLMediaElement) return; // the arrows move in the film
        if (event.key === "ArrowLeft") go(index - 1);
        if (event.key === "ArrowRight") go(index + 1);
      }}
    >
      <div className="stage">
        {media?.url && media.kind === "photo" && <img src={media.url} alt={name} />}
        {media?.url && media.kind === "video" && (
          // biome-ignore lint/a11y/useMediaCaption: the source gives no captions
          <video key={media.id} src={media.url} controls autoPlay aria-label={name} />
        )}
      </div>
      <div className="actions">
        {total > 1 && (
          <>
            <Button disabled={index === 0} onClick={() => go(index - 1)}>
              {t("feed.previous")}
            </Button>
            <Button disabled={index === total - 1} onClick={() => go(index + 1)}>
              {t("feed.next")}
            </Button>
            <span role="status">
              {t("jobs.of", { done: number(index + 1), total: number(total) })}
            </span>
          </>
        )}
        {caption}
        {media?.url && (
          <a href={media.url} target="_blank" rel="noopener">
            {t("feed.open_file")}
          </a>
        )}
        <Button onClick={onClose}>{t("feed.close")}</Button>
      </div>
    </dialog>
  );
}
