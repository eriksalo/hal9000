import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { z } from 'astro/zod';

const guide = defineCollection({
  loader: glob({ pattern: '**/*.mdx', base: './src/content', generateId: ({ entry }) => entry.replace(/\.mdx$/, '') }),
  schema: z.object({
    title: z.string(),
    nav: z.string(),
    code: z.string().length(3),
    color: z.string(),
    summary: z.string(),
    image: z.string().optional(),
    imageAlt: z.string().optional(),
    imageFit: z.enum(['photo', 'render']).default('photo'),
  }),
});

export const collections = { guide };
