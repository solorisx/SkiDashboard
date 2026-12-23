/** The Slopelog mark, 48 px. Each theme shows one of the two pictures. By address: static/brand/ isn't in the client's build stage. */
export function Mark({ alt }: { alt: string }) {
  return (
    <>
      <img src="/static/brand/mark.svg" alt={alt} width={48} height={48} className="dark:hidden" />
      <img src="/static/brand/mark-dark.svg" alt={alt} width={48} height={48} className="hidden dark:block" />
    </>
  );
}
