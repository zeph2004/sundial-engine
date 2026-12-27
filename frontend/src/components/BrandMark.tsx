import React from "react";

export interface BrandMarkProps {
  variant?: "light" | "dark" | "print";
  size?: number;
  alt?: string;
  className?: string;
}

/**
 * Single swappable product brand mark component.
 * Renders strictly from `/brand/mark-${variant}.svg` so replacing the files in
 * `frontend/public/brand/` updates every UI logo with zero code edits.
 */
export const BrandMark: React.FC<BrandMarkProps> = ({
  variant = "light",
  size = 28,
  alt = "Sundial",
  className = "",
}) => {
  const src = `/brand/mark-${variant}.svg`;
  return (
    <span
      className={`sd-brand-mark ${className}`.trim()}
      style={{
        width: size,
        height: size,
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        flexShrink: 0,
      }}
    >
      <img
        src={src}
        alt={alt}
        width={size}
        height={size}
        style={{
          width: "100%",
          height: "100%",
          objectFit: "contain",
          display: "block",
        }}
      />
    </span>
  );
};
