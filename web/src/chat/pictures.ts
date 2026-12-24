// Pictures for a chat turn: read in the browser and scaled down before they are sent.

export const maxPictures = 4;
const longestSide = 1280;
const quality = 0.85;

// One picture as a JPEG data: URL no wider or taller than longestSide.
export async function pictureFrom(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error(`${file.name || "That file"} is not a picture.`);
  const bitmap = await createImageBitmap(file).catch(() => {
    throw new Error(`${file.name || "That picture"} could not be read.`);
  });
  const scale = Math.min(1, longestSide / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("This browser cannot prepare pictures.");
  // A transparent PNG becomes white, not black, as a JPEG.
  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas.toDataURL("image/jpeg", quality);
}

// The picture files among what was pasted or dropped.
export function pictureFiles(items: DataTransferItemList | FileList | null | undefined): File[] {
  if (!items) return [];
  const files: File[] = [];
  for (const item of Array.from(items as ArrayLike<DataTransferItem | File>)) {
    const file = item instanceof File ? item : item.kind === "file" ? item.getAsFile() : null;
    if (file && file.type.startsWith("image/")) files.push(file);
  }
  return files;
}
