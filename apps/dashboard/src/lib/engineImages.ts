// The optional media runtime must be explicitly provided by the site.
export const diffusionImage = import.meta.env.VITE_DIFFUSION_IMAGE?.trim() ?? "";
