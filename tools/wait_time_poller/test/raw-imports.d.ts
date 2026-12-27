declare module "*.sql?raw" {
  const content: string;
  export default content;
}

declare module "*.jsonc?raw" {
  const content: string;
  export default content;
}
