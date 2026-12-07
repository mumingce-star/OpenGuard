import { useEffect, useState } from "react";

export function useDebouncedText(text: string) {
  const [settled, setSettled] = useState(text);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(text), 220);
    return () => window.clearTimeout(timer);
  }, [text]);
  return settled;
}
