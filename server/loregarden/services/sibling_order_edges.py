"""How an edge that orders a ticket after an overlapping sibling is marked."""

#: `TicketDependency.created_by` on an edge `sibling_overlap_order` linked. Its
#: own module so `replaced_plan`, which that module reads, can name the edges.
ORDER_CREATED_BY = "sibling_overlap_order"
