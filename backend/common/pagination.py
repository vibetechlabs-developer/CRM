from rest_framework.pagination import PageNumberPagination


class OptionalPageSizePagination(PageNumberPagination):
    """Keep the default page of 10, but let bulk callers request a larger page."""

    page_size_query_param = "page_size"
    max_page_size = 100
