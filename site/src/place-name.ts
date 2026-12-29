/** A place's name inside a sentence. D.C. is the only one that needs "the". */
export const withArticle = (name: string): string => (name === 'District of Columbia' ? `the ${name}` : name);
