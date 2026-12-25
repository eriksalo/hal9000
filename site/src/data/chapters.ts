import { getCollection, type CollectionEntry } from 'astro:content';

export type Chapter = CollectionEntry<'guide'> & { url: string; book: Book };
export type Book = 'fullsize' | 'mini' | 'reference';

export const BOOKS: Record<Book, { label: string; blurb: string }> = {
  fullsize: { label: 'Full size', blurb: 'Self-contained, on a Raspberry Pi 5' },
  mini: { label: 'Mini', blurb: '70% scale, with its brain on your network' },
  reference: { label: 'How it works', blurb: 'Architecture, running costs, using HAL' },
};

/** `fullsize/02-parts` -> `/fullsize/parts/`; the 01 chapter is the book's front page. */
function urlOf(id: string): string {
  const [book, file = ''] = id.split('/');
  return file.startsWith('01-') ? `/${book}/` : `/${book}/${file.replace(/^\d+-/, '')}/`;
}

export async function getChapters(book?: Book): Promise<Chapter[]> {
  const entries = await getCollection('guide');
  return entries
    .map((entry) => Object.assign(entry, { url: urlOf(entry.id), book: entry.id.split('/')[0] as Book }))
    .filter((chapter) => !book || chapter.book === book)
    .sort((a, b) => a.id.localeCompare(b.id));
}
