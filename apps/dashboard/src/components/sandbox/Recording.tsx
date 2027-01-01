import { useEffect, useRef } from "react";

export function Recording({ blob }: { blob: Blob }) {
  const player = useRef<HTMLAudioElement>(null);
  useEffect(() => {
    const url = URL.createObjectURL(blob);
    player.current!.src = url;
    return () => URL.revokeObjectURL(url);
  }, [blob]);
  return <audio className="w-full" controls aria-label="Voice reply" ref={player} />;
}
