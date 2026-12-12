import { resizeImage } from "@earendil-works/pi-coding-agent";
import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { open, realpath } from "node:fs/promises";
import { join } from "node:path";

const PNG_SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const MAX_SOURCE_BYTES = 4 * 1024 * 1024;
const MAX_INLINE_BYTES = 1536 * 1024;
const MAX_INLINE_DIMENSION = 2400;

type Picture = { status?: string; path?: string; sha256?: string; bytes?: number };
type Task = { tfl_id?: string; snapshot?: string; shell_artifacts?: { picture?: Picture } };

async function readPicture(projectRoot: string, task: Task, picture: Picture) {
  if (!task.snapshot || !/^[a-f0-9]{64}$/.test(task.snapshot) || !task.tfl_id ||
      !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$/.test(task.tfl_id) || task.tfl_id.includes("..") ||
      !picture.sha256 || !/^[a-f0-9]{64}$/.test(picture.sha256)) {
    throw new Error("表壳截图元数据无效。");
  }
  const expected = join(await realpath(projectRoot), ".tfl", "snapshots", task.snapshot,
    "shell_picture", task.tfl_id + ".png");
  if (picture.path !== expected || await realpath(expected) !== expected) {
    throw new Error("截图路径与当前任务不符。");
  }
  const handle = await open(expected, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = await handle.stat();
    const { size } = info;
    if (size !== picture.bytes || size < 33 || size > MAX_SOURCE_BYTES || !info.isFile()) {
      throw new Error("表壳截图大小或文件类型无效。");
    }
    const bytes = await handle.readFile();
    if (bytes.length !== size || !bytes.subarray(0, 8).equals(PNG_SIGNATURE) ||
        createHash("sha256").update(bytes).digest("hex") !== picture.sha256) {
      throw new Error("表壳截图与预处理记录不符。");
    }
    return bytes;
  } finally {
    await handle.close();
  }
}

export async function shellPictureContent(projectRoot: string, task: Task | undefined,
  model: ExtensionContext["model"], includeImage = true) {
  const picture = task?.shell_artifacts?.picture;
  if (!task || !includeImage || !model?.input?.includes("image") || picture?.status !== "available") return [];
  try {
    const source = await readPicture(projectRoot, task, picture);
    const limits = model.inputLimits?.images?.resize;
    const caps = {
      maxWidth: Math.min(MAX_INLINE_DIMENSION, limits?.maxWidth ?? MAX_INLINE_DIMENSION),
      maxHeight: Math.min(MAX_INLINE_DIMENSION, limits?.maxHeight ?? MAX_INLINE_DIMENSION),
      maxBytes: Math.min(MAX_INLINE_BYTES, limits?.maxBytes ?? MAX_INLINE_BYTES),
      jpegQuality: limits?.jpegQuality,
    };
    const width = source.readUInt32BE(16), height = source.readUInt32BE(20);
    if (width <= caps.maxWidth && height <= caps.maxHeight && source.length <= caps.maxBytes) {
      return [{ type: "image" as const, data: source.toString("base64"), mimeType: "image/png" }];
    }
    const resized = await resizeImage(source, "image/png", caps);
    if (resized) return [{ type: "image" as const, data: resized.data, mimeType: resized.mimeType }];
    return [{ type: "text" as const, text: "表壳截图超过此模型可用的图片尺寸，请使用结构化 Shell 或在 localhost 审阅页查看原尺寸截图。" }];
  } catch {
    return [{ type: "text" as const, text: "表壳截图读取或校验失败。可继续使用结构化 Shell，重新预处理可刷新截图。" }];
  }
}
