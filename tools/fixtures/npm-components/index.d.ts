import type * as React from "react";
export type Options = {text: string};
export function caption(options?: Options): string;
export function original(file: Pick<File, "name" | "type" | "size" | "lastModified">): string;
export type RibbonProps = {children?: React.ReactNode; "aria-label"?: string};
export type MarkProps = {
  "aria-label"?: string;
  tone?: "warm" | "cool";
  onPick?: (event: React.MouseEvent<HTMLElement>) => void;
  onSend?: (event: React.FormEvent<HTMLFormElement>) => void;
  onClear?: () => void;
  onFile?: (file: File) => void;
};
export const Ribbon: ((props?: RibbonProps) => React.ReactNode) & {
  Mark: React.NamedExoticComponent<MarkProps>;
};
export function Auto(props: {"aria-label"?: string; special?: symbol}): React.ReactNode;
export function actions(): Array<(() => string) | null>;
export function invoke(values: Array<(() => string) | null>): string;
