from rest_framework.exceptions import NotAcceptable
from rest_framework.negotiation import DefaultContentNegotiation


class AlwaysJSON(DefaultContentNegotiation):
    """Answer with the first renderer instead of a 406.

    Production only offers JSON. A client that asks for text/html alone (a
    health checker, a curl one-liner) should still get the JSON body.
    """

    def select_renderer(self, request, renderers, format_suffix=None):
        try:
            return super().select_renderer(request, renderers, format_suffix)
        except NotAcceptable:
            return (renderers[0], renderers[0].media_type)
