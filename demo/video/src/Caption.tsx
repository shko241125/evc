import { Easing, interpolate, useCurrentFrame } from "remotion";
import { C, SANS } from "./theme";

// A Korean subtitle line. `from`/`to` are frames within the scene.
export const Caption: React.FC<{
  readonly text: string;
  readonly from: number;
  readonly to: number;
}> = ({ text, from, to }) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(
    frame,
    [from, from + 8, to - 8, to],
    [0, 1, 1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" },
  );
  const lift = interpolate(frame, [from, from + 10], [14, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.bezier(0.16, 1, 0.3, 1),
  });
  return (
    <div
      style={{
        position: "absolute",
        left: 60,
        right: 60,
        bottom: 54,
        textAlign: "center",
        fontFamily: SANS,
        fontWeight: 700,
        fontSize: 44,
        lineHeight: 1.25,
        color: C.text,
        opacity,
        translate: `0px ${lift}px`,
        textShadow: "0 2px 12px rgba(0,0,0,0.8)",
      }}
    >
      {text}
    </div>
  );
};
