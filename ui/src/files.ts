// Files that the user adds to a message. They stay on this page until it is sent.

import type { Attachment } from "./protocol.ts";

export const MAX_FILES = 10, MAX_BYTES = 50_000_000;
const MAX_EDGE = 2000;

export interface Added {
  name: string;
  /** a small picture of it, as a data: URL */
  preview?: string;
  size?: number;
  /** its content, or the number under which the desktop shell knows it */
  from: { blob: Blob } | { dropped: number } | { sent: Attachment; fromParent?: boolean };
}

export const isPicture = (name: string, type: string) =>
  /^image\/(?!svg)/.test(type) || (!type && /\.(png|jpe?g|webp|gif)$/i.test(name));

// A picture goes along with every later request, so its size counts each time.
// Drawing it anew also leaves out what a photo knows besides, like its place.
export async function shrink(name: string, file: Blob): Promise<Added> {
  const bitmap = await createImageBitmap(file);
  const draw = (edge: number) => {
    const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext("2d")!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return canvas;
  };
  const canvas = draw(MAX_EDGE);
  const encode = (kind: string) => new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error(kind))), kind, 0.85));
  let blob = file.type === "image/jpeg" ? null : await encode("image/png"); // sharp text, if it stays small
  if (!blob || blob.size > 400_000) {
    const context = canvas.getContext("2d")!;
    context.globalCompositeOperation = "destination-over"; // JPEG has no transparency: white below
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    const jpeg = await encode("image/jpeg");
    if (!blob || jpeg.size < blob.size) blob = jpeg;
  }
  return { name, preview: draw(160).toDataURL(), from: { blob } };
}

/** The files of a paste, or null if its text is meant. */
export function pasted(data: DataTransfer): File[] | Promise<File[]> | null {
  if (!data.types.length) return pictureInClipboard();
  // cells and paragraphs copied from Office come as text, HTML and a picture: the text is meant
  if (!data.files.length || (data.types.includes("text/plain") && data.types.includes("text/html"))) return null;
  return [...data.files];
}

// WebKitGTK, which the desktop window uses on Linux, announces a paste without
// saying that there is a picture. Its other clipboard API does have the picture.
async function pictureInClipboard(): Promise<File[]> {
  try {
    const [item] = await navigator.clipboard.read();
    const type = item?.types.find((t) => t.startsWith("image/"));
    return type ? [new File([await item!.getType(type)], "image.png", { type })] : [];
  } catch {
    return []; // nothing there, or not allowed
  }
}
