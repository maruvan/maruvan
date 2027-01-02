import { dropSession } from "../session.ts";
import { ApiError, authorization, PREFIX } from "./client.ts";
import { type ErrorDocument, OPERATIONS, type Upload } from "./schema.ts";

/** Send the content of a file (FR-UI-14). `fetch` does not say how much of it has gone. */
export function sendFile(
  uploadId: string,
  file: File,
  onSent: (bytes: number) => void,
  signal: AbortSignal,
): Promise<Upload> {
  const [method, template] = OPERATIONS.receive_file;
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open(method, PREFIX + template.replace("{upload_id}", encodeURIComponent(uploadId)));
    for (const [name, value] of Object.entries(authorization())) {
      request.setRequestHeader(name, value);
    }
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.responseType = "json";
    request.upload.onprogress = (event) => onSent(event.loaded);
    request.onload = () => {
      if (request.status === 200) return resolve(request.response as Upload);
      if (request.status === 401) dropSession();
      const failure = (request.response as ErrorDocument | null)?.error;
      reject(new ApiError(failure ?? { code: "error", message: `HTTP ${request.status}` }));
    };
    // the browser does not say whether the server or the file is gone
    request.onerror = async () => {
      const code = (await canRead(file)) ? "offline" : "file_unreadable";
      reject(new ApiError({ code, message: file.name }));
    };
    request.onabort = () => reject(new ApiError({ code: "cancelled" }));
    signal.addEventListener("abort", () => request.abort(), { once: true });
    request.send(file);
  });
}

const canRead = (file: File): Promise<boolean> =>
  file
    .slice(0, 1)
    .arrayBuffer()
    .then(
      () => true,
      () => false,
    );
