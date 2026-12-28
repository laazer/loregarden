/** What a stored capture is, read off its file name: the server names it by what it sniffed. */
export function isVideo(src: string): boolean {
  return /\.mp4$/i.test(src);
}

/**
 * A video's address for drawing its opening picture. WebKit, which the desktop
 * app runs in, draws nothing for a paused video unless it is asked for a time.
 */
export function posterSrc(src: string): string {
  return `${src}#t=0.1`;
}

/** What a set of captures is called, so a heading never counts a film among screenshots. */
export function shotsTitle(sources: string[]): string {
  const videos = sources.filter(isVideo).length;
  if (videos === 0) return "Screenshots";
  if (videos < sources.length) return "Screenshots and video";
  return videos === 1 ? "Video" : "Videos";
}
