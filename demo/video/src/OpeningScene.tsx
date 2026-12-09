import {
  AbsoluteFill,
  Easing,
  interpolate,
  useCurrentFrame,
} from "remotion";
import { C, MONO, SANS } from "./theme";

const LEVELS = [
  { ko: "조언", en: "advise", color: C.blue },
  { ko: "제한", en: "restrict", color: C.yellow },
  { ko: "강제", en: "enforce", color: C.red },
];

export const OpeningScene: React.FC = () => {
  const frame = useCurrentFrame();
  const ease = Easing.bezier(0.16, 1, 0.3, 1);
  const title = interpolate(frame, [4, 24], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: ease,
  });
  const sub = interpolate(frame, [22, 40], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: ease,
  });
  return (
    <AbsoluteFill
      style={{
        backgroundColor: C.bg,
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      <div
        style={{
          fontFamily: MONO,
          fontWeight: 800,
          fontSize: 124,
          color: C.text,
          opacity: title,
          scale: interpolate(title, [0, 1], [0.94, 1]),
        }}
      >
        evc <span style={{ color: C.accent }}>0.5.0</span>
      </div>
      <div
        style={{
          marginTop: 10,
          fontFamily: SANS,
          fontWeight: 700,
          fontSize: 52,
          color: C.text,
          opacity: sub,
          translate: `0px ${interpolate(sub, [0, 1], [16, 0])}px`,
        }}
      >
        규칙의 단계, 그리고 남는 자원
      </div>
      <div style={{ display: "flex", gap: 28, marginTop: 46 }}>
        {LEVELS.map((level, i) => {
          const at = 48 + i * 12;
          const shown = interpolate(frame, [at, at + 14], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: ease,
          });
          return (
            <div
              key={level.en}
              style={{
                border: `3px solid ${level.color}`,
                borderRadius: 18,
                padding: "12px 34px",
                fontFamily: SANS,
                fontWeight: 700,
                fontSize: 44,
                color: level.color,
                opacity: shown,
                translate: `0px ${interpolate(shown, [0, 1], [20, 0])}px`,
              }}
            >
              {level.ko}
              <span
                style={{
                  fontFamily: MONO,
                  fontWeight: 400,
                  fontSize: 26,
                  marginLeft: 14,
                  color: C.dim,
                }}
              >
                {level.en}
              </span>
            </div>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};
