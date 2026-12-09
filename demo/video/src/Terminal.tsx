import { interpolate, useCurrentFrame } from "remotion";
import { C, MONO } from "./theme";

export type Mark = { readonly find: string; readonly color: string };

const paint = (line: string, marks: readonly Mark[]) => {
  let parts: { text: string; color?: string }[] = [{ text: line }];
  for (const mark of marks) {
    parts = parts.flatMap((part) => {
      if (part.color || !part.text.includes(mark.find)) return [part];
      const [head, ...rest] = part.text.split(mark.find);
      return [
        { text: head },
        { text: mark.find, color: mark.color },
        { text: rest.join(mark.find) },
      ];
    });
  }
  return parts.map((part, i) => (
    <span
      key={i}
      style={{
        color: part.color,
        fontWeight: part.color ? 700 : 400,
      }}
    >
      {part.text}
    </span>
  ));
};

// A terminal window. The command is typed, then the captured lines appear
// two frames apart, the way output scrolls in.
export const Terminal: React.FC<{
  readonly title: string;
  readonly command: string;
  readonly lines: readonly string[];
  readonly marks?: readonly Mark[];
  readonly start?: number;
  readonly height?: number;
  readonly top?: number;
  readonly fontSize?: number;
}> = ({
  title,
  command,
  lines,
  marks = [],
  start = 6,
  height = 470,
  top = 44,
  fontSize = 23,
}) => {
  const frame = useCurrentFrame();
  const typed = Math.round(
    interpolate(frame, [start, start + 22], [0, command.length], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    }),
  );
  const outputAt = start + 32;
  const cursor = frame < outputAt && Math.floor(frame / 8) % 2 === 0;
  const appear = interpolate(frame, [0, 10], [0, 1], {
    extrapolateRight: "clamp",
  });
  return (
    <div
      style={{
        position: "absolute",
        left: 70,
        right: 70,
        top,
        height,
        borderRadius: 14,
        border: `1px solid ${C.border}`,
        backgroundColor: C.panel,
        overflow: "hidden",
        opacity: appear,
        boxShadow: "0 24px 60px rgba(0,0,0,0.45)",
      }}
    >
      <div
        style={{
          height: 40,
          backgroundColor: C.bar,
          display: "flex",
          alignItems: "center",
          paddingLeft: 18,
          gap: 9,
          fontFamily: MONO,
          fontSize: 17,
          color: C.dim,
        }}
      >
        {[C.red, C.yellow, C.green].map((color) => (
          <div
            key={color}
            style={{
              width: 13,
              height: 13,
              borderRadius: 7,
              backgroundColor: color,
            }}
          />
        ))}
        <span style={{ marginLeft: 12 }}>{title}</span>
      </div>
      <div
        style={{
          padding: "16px 26px",
          fontFamily: MONO,
          fontSize,
          lineHeight: 1.48,
          color: C.text,
          whiteSpace: "pre-wrap",
        }}
      >
        <div>
          <span style={{ color: C.green }}>$ </span>
          {command.slice(0, typed)}
          <span style={{ opacity: cursor ? 1 : 0 }}>▌</span>
        </div>
        {lines.map((line, i) => {
          const at = outputAt + i * 2;
          const opacity = interpolate(frame, [at, at + 3], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          });
          return (
            <div key={i} style={{ opacity, minHeight: fontSize * 1.48 }}>
              {paint(line, marks)}
            </div>
          );
        })}
      </div>
    </div>
  );
};
