CREATE TABLE public.supported (
    id bigint PRIMARY KEY
);

CREATE VIEW public.unsupported_view AS
SELECT id FROM public.supported;

CREATE FUNCTION public.unsupported_function()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RETURN NEW;
END;
$$;
